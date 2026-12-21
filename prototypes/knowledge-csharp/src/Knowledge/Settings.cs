using System.Globalization;
using Npgsql;
using RabbitMQ.Client;

namespace Knowledge;

/// <summary>The same environment variables and defaults as the Python service.</summary>
internal sealed record Settings(string DatabaseConnectionString, ConnectionFactory Rabbit, CapturePolicy Policy)
{
    /// <exception cref="FormatException">A number in the environment does not parse.</exception>
    public static Settings FromEnvironment()
    {
        var database = new NpgsqlConnectionStringBuilder
        {
            Host = Env("DB_HOST", "swecc-db-instance"),
            Port = EnvInt("DB_PORT", 5432),
            Database = Env("DB_NAME", "swecc"),
            Username = Env("DB_USER", "swecc"),
            Password = Env("DB_PASSWORD", "swecc_dev_password"),
        };
        var rabbit = new ConnectionFactory
        {
            HostName = Env("RABBIT_HOST", "swecc-rabbitmq-instance"),
            Port = EnvInt("RABBIT_PORT", 5672),
            VirtualHost = Env("RABBIT_VHOST", "/"),
            UserName = Env("KNOWLEDGE_RABBIT_USER", "guest"),
            Password = Env("KNOWLEDGE_RABBIT_PASS", "guest"),
            ClientProvidedName = "knowledge",
            AutomaticRecoveryEnabled = false, // Consumer reconnects by itself.
        };
        var policy = new CapturePolicy(
            WatchedChannels: WatchedChannels(Env("KNOWLEDGE_CHANNEL_IDS", "")),
            MinimumMembership: TimeSpan.FromDays(EnvInt("KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS", 7)),
            OptInWait: TimeSpan.FromHours(EnvInt("KNOWLEDGE_OPT_IN_WAIT_HOURS", 24)));
        return new Settings(database.ConnectionString, rabbit, policy);
    }

    private static HashSet<long> WatchedChannels(string commaSeparated) =>
        commaSeparated
            .Split(',', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries)
            .Select(id => Parse<long>("KNOWLEDGE_CHANNEL_IDS", id))
            .ToHashSet();

    private static string Env(string key, string fallback) => Environment.GetEnvironmentVariable(key) ?? fallback;

    private static int EnvInt(string key, int fallback) =>
        Environment.GetEnvironmentVariable(key) is { } text ? Parse<int>(key, text) : fallback;

    private static T Parse<T>(string key, string text)
        where T : IParsable<T> =>
        T.TryParse(text, CultureInfo.InvariantCulture, out var value)
            ? value
            : throw new FormatException($"{key}: \"{text}\" is not a whole number");
}
