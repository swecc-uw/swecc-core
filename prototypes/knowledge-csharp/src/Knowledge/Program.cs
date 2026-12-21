// Prototype of services/knowledge in C#: the same events, policy, SQL and /health reply.
// Migrations and the admin CLI stay in the Python service.
using System.Runtime.InteropServices;
using Knowledge;
using Npgsql;

Settings settings;
try
{
    settings = Settings.FromEnvironment();
}
catch (FormatException invalid)
{
    Log.Error($"stopped error=\"{invalid.Message}\"");
    return 1;
}

using var stopping = new CancellationTokenSource();
using var onTerminate = PosixSignalRegistration.Create(PosixSignal.SIGTERM, Stop);
using var onInterrupt = PosixSignalRegistration.Create(PosixSignal.SIGINT, Stop);

// Npgsql opens no connection until the first query, so Postgres need not be up at startup.
await using var database = new NpgsqlSlimDataSourceBuilder(settings.DatabaseConnectionString).Build();
var consumer = new Consumer(settings.Rabbit, new CaptureService(settings.Policy, new MessageStore(database)));
var health = new HealthServer(8012, () => new Health(consumer.IsConsuming, settings.Policy.WatchedChannels.Count));

Task[] running = [consumer.RunAsync(stopping.Token), health.RunAsync(stopping.Token)];
await Task.WhenAny(running);
stopping.Cancel();
await Task.WhenAll(running); // Rethrows what ended early, such as port 8012 being taken.
return 0;

void Stop(PosixSignalContext signal)
{
    signal.Cancel = true; // Shut down cleanly instead of being killed.
    stopping.Cancel();
}
