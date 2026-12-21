using System.Net;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace Knowledge;

internal sealed record Health(bool ConsumerConnected, int WatchedChannels);

[JsonSourceGenerationOptions(PropertyNamingPolicy = JsonKnownNamingPolicy.SnakeCaseLower)]
[JsonSerializable(typeof(Health))]
internal sealed partial class HealthJson : JsonSerializerContext;

/// <summary>
/// Serves GET /health. HttpListener rather than ASP.NET Core: measured on hello-world builds,
/// it makes the binary 3.5 MB and the idle process 11 MB smaller, which matters more here
/// than routing or middleware for one route.
/// </summary>
internal sealed class HealthServer(int port, Func<Health> currentHealth)
{
    public async Task RunAsync(CancellationToken stopping)
    {
        using var listener = new HttpListener();
        listener.Prefixes.Add($"http://*:{port}/");
        listener.Start();
        await using var stop = stopping.Register(listener.Stop);
        while (!stopping.IsCancellationRequested)
        {
            HttpListenerContext context;
            try
            {
                context = await listener.GetContextAsync();
            }
            catch (Exception) when (stopping.IsCancellationRequested)
            {
                return;
            }
            Respond(context);
        }
    }

    private void Respond(HttpListenerContext context)
    {
        using var response = context.Response;
        if (context.Request is not { HttpMethod: "GET", Url.AbsolutePath: "/health" })
        {
            response.StatusCode = (int)HttpStatusCode.NotFound;
            return;
        }
        var body = JsonSerializer.SerializeToUtf8Bytes(currentHealth(), HealthJson.Default.Health);
        response.ContentType = "application/json";
        response.ContentLength64 = body.Length;
        response.OutputStream.Write(body);
    }
}
