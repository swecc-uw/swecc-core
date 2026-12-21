using RabbitMQ.Client;
using RabbitMQ.Client.Events;

namespace Knowledge;

/// <summary>
/// Consumes bot events one at a time. RabbitMQ.Client's automatic recovery does not retry a
/// failed first connection, so it is off and each lost connection starts a new session here.
/// </summary>
internal sealed class Consumer(ConnectionFactory factory, CaptureService capture)
{
    private const string Exchange = "swecc-bot-exchange";
    private const string Queue = "knowledge.discord-message";
    private static readonly TimeSpan RetryDelay = TimeSpan.FromSeconds(1);

    private static readonly string[] RoutingKeys =
    [
        "discord.message",
        "discord.message.edit",
        "discord.message.delete",
        "discord.knowledge.opt_out",
        "discord.knowledge.opt_in",
        "discord.member.leave",
    ];

    private volatile bool consuming;

    public bool IsConsuming => consuming;

    public async Task RunAsync(CancellationToken stopping)
    {
        while (!stopping.IsCancellationRequested)
        {
            string reason;
            try
            {
                reason = await ConsumeUntilClosedAsync(stopping);
            }
            catch (OperationCanceledException) when (stopping.IsCancellationRequested)
            {
                return;
            }
            catch (Exception error)
            {
                reason = error.Message;
            }
            finally
            {
                consuming = false;
            }
            Log.Warn($"lost RabbitMQ, reconnecting error=\"{reason}\"");
            await Task.Delay(RetryDelay, stopping).ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing);
        }
    }

    /// <returns>Why the broker closed the channel.</returns>
    private async Task<string> ConsumeUntilClosedAsync(CancellationToken stopping)
    {
        await using var connection = await factory.CreateConnectionAsync(stopping);
        await using var channel = await connection.CreateChannelAsync(cancellationToken: stopping);
        var closed = new TaskCompletionSource<ShutdownEventArgs>(TaskCreationOptions.RunContinuationsAsynchronously);
        channel.ChannelShutdownAsync += (_, shutdown) =>
        {
            closed.TrySetResult(shutdown);
            return Task.CompletedTask;
        };

        await channel.BasicQosAsync(prefetchSize: 0, prefetchCount: 1, global: false, stopping);
        // Not durable, to match how the bot and the other consumers declare it.
        await channel.ExchangeDeclareAsync(Exchange, ExchangeType.Topic, durable: false, autoDelete: false,
            cancellationToken: stopping);
        await channel.QueueDeclareAsync(Queue, durable: true, exclusive: false, autoDelete: false,
            cancellationToken: stopping);
        foreach (var routingKey in RoutingKeys)
        {
            await channel.QueueBindAsync(Queue, Exchange, routingKey, cancellationToken: stopping);
        }

        var consumer = new AsyncEventingBasicConsumer(channel);
        consumer.ReceivedAsync += (_, delivery) => OnDeliveryAsync(channel, delivery, stopping);
        await channel.BasicConsumeAsync(Queue, autoAck: false, consumer, stopping);
        consuming = true;
        Log.Info($"consuming routing_keys=\"{string.Join(", ", RoutingKeys)}\" exchange={Exchange}");

        return (await closed.Task.WaitAsync(stopping)).ReplyText;
    }

    private async Task OnDeliveryAsync(IChannel channel, BasicDeliverEventArgs delivery, CancellationToken stopping)
    {
        Event @event;
        try
        {
            @event = EventParser.Parse(delivery.Body);
        }
        catch (MalformedEventException malformed)
        {
            Log.Warn($"dropping malformed event problems=\"{malformed.Message}\"");
            await channel.BasicRejectAsync(delivery.DeliveryTag, requeue: false);
            return;
        }

        string outcome;
        try
        {
            outcome = await capture.HandleAsync(@event, stopping);
        }
        catch (Exception error) when (!stopping.IsCancellationRequested)
        {
            Log.Error($"could not apply event event_type={@event.Type} subject=\"{@event.Subject}\" error=\"{error.Message}\"");
            await Task.Delay(RetryDelay, stopping);
            await channel.BasicNackAsync(delivery.DeliveryTag, multiple: false, requeue: true);
            return;
        }
        Log.Info($"applied event_type={@event.Type} subject=\"{@event.Subject}\" outcome=\"{outcome}\"");
        await channel.BasicAckAsync(delivery.DeliveryTag, multiple: false);
    }
}
