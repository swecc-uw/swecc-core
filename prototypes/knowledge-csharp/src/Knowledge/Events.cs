using System.Globalization;
using System.Text.Json;

namespace Knowledge;

/// <summary>One message the bot published to swecc-bot-exchange.</summary>
internal abstract record Event
{
    public abstract string Type { get; }
    public abstract string Subject { get; }
}

internal sealed record MessageCreated(
    long MessageId,
    long ChannelId,
    long? ParentChannelId,
    long? ReplyToId,
    long AuthorId,
    bool AuthorIsBot,
    bool AuthorVerified,
    DateTimeOffset? AuthorJoinedAt,
    string Content,
    DateTimeOffset CreatedAt) : Event
{
    public override string Type => "message";
    public override string Subject => $"message {MessageId}";
}

internal sealed record MessageEdited(long MessageId, long ChannelId, string Content, DateTimeOffset EditedAt) : Event
{
    public override string Type => "message_edit";
    public override string Subject => $"message {MessageId}";
}

internal sealed record MessageDeleted(long MessageId, long ChannelId) : Event
{
    public override string Type => "message_delete";
    public override string Subject => $"message {MessageId}";
}

internal sealed record MemberOptedOut(long AuthorId, DateTimeOffset RequestedAt) : Event
{
    public override string Type => "knowledge_opt_out";
    public override string Subject => $"member {AuthorId}";
}

internal sealed record MemberOptedIn(long AuthorId, DateTimeOffset RequestedAt) : Event
{
    public override string Type => "knowledge_opt_in";
    public override string Subject => $"member {AuthorId}";
}

internal sealed record MemberLeft(long AuthorId) : Event
{
    public override string Type => "member_leave";
    public override string Subject => $"member {AuthorId}";
}

/// <summary>Lists every fault of a rejected event and none of its content.</summary>
internal sealed class MalformedEventException(IReadOnlyList<string> problems)
    : Exception(string.Join("; ", problems))
{
    public IReadOnlyList<string> Problems { get; } = problems;
}

internal static class EventParser
{
    /// <summary>Accepts only the event types this service handles.</summary>
    /// <exception cref="MalformedEventException">The body is not one of those events.</exception>
    public static Event Parse(ReadOnlyMemory<byte> body)
    {
        using var document = TryParseJson(body);
        if (document?.RootElement.ValueKind != JsonValueKind.Object)
        {
            throw new MalformedEventException(["body is not a JSON object"]);
        }
        var payload = new Payload(document.RootElement);
        Event? parsed = payload.String("event_type") switch
        {
            "message" => new MessageCreated(
                MessageId: payload.Long("message_id"),
                ChannelId: payload.Long("channel_id"),
                ParentChannelId: payload.NullableLong("parent_channel_id"),
                ReplyToId: payload.NullableLong("reply_to_id"),
                AuthorId: payload.Long("discord_id"),
                AuthorIsBot: payload.Bool("author_is_bot"),
                AuthorVerified: payload.Bool("author_verified"),
                AuthorJoinedAt: payload.NullableTimestamp("author_joined_at"),
                Content: payload.String("content"),
                CreatedAt: payload.Timestamp("created_at")),
            "message_edit" => new MessageEdited(
                MessageId: payload.Long("message_id"),
                ChannelId: payload.Long("channel_id"),
                Content: payload.String("content"),
                EditedAt: payload.Timestamp("edited_at")),
            "message_delete" => new MessageDeleted(
                MessageId: payload.Long("message_id"),
                ChannelId: payload.Long("channel_id")),
            "knowledge_opt_out" => new MemberOptedOut(
                AuthorId: payload.Long("discord_id"),
                RequestedAt: payload.Timestamp("requested_at")),
            "knowledge_opt_in" => new MemberOptedIn(
                AuthorId: payload.Long("discord_id"),
                RequestedAt: payload.Timestamp("requested_at")),
            "member_leave" => new MemberLeft(AuthorId: payload.Long("discord_id")),
            _ => null,
        };
        if (parsed is null && payload.Problems.Count == 0)
        {
            payload.Problems.Add("event_type: not handled here");
        }
        return payload.Problems.Count == 0 ? parsed! : throw new MalformedEventException(payload.Problems);
    }

    private static JsonDocument? TryParseJson(ReadOnlyMemory<byte> body)
    {
        try
        {
            return JsonDocument.Parse(body);
        }
        catch (JsonException)
        {
            return null;
        }
    }

    /// <summary>Reads fields out of a JSON object and remembers every problem.</summary>
    private sealed class Payload(JsonElement fields)
    {
        // RFC 3339 needs a zone. JsonElement.GetDateTimeOffset would accept a timestamp without one.
        private static readonly string[] Rfc3339 =
            ["yyyy-MM-dd'T'HH:mm:ss.FFFFFFFzzz", "yyyy-MM-dd'T'HH:mm:ss.FFFFFFF'Z'"];

        private delegate bool Reader<T>(JsonElement element, out T value);

        public List<string> Problems { get; } = [];

        public long Long(string key) => Required<long>(key, TryReadLong);

        public long? NullableLong(string key) => RequiredButNullable<long>(key, TryReadLong);

        public bool Bool(string key) => Required<bool>(key, TryReadBool);

        public string String(string key) => Required<string>(key, TryReadString);

        public DateTimeOffset Timestamp(string key) => Required<DateTimeOffset>(key, TryReadTimestamp);

        public DateTimeOffset? NullableTimestamp(string key) => RequiredButNullable<DateTimeOffset>(key, TryReadTimestamp);

        private T Required<T>(string key, Reader<T> read)
        {
            if (!fields.TryGetProperty(key, out var element))
            {
                Problems.Add($"{key}: missing");
            }
            else if (element.ValueKind == JsonValueKind.Null)
            {
                Problems.Add($"{key}: must not be null");
            }
            else if (read(element, out var value))
            {
                return value;
            }
            else
            {
                Problems.Add($"{key}: wrong type");
            }
            return default!;
        }

        // Still requires the key: a bot too old to send it is not trusted.
        private T? RequiredButNullable<T>(string key, Reader<T> read)
            where T : struct =>
            fields.TryGetProperty(key, out var element) && element.ValueKind == JsonValueKind.Null
                ? null
                : Required(key, read);

        private static bool TryReadLong(JsonElement element, out long value)
        {
            value = 0;
            return element.ValueKind == JsonValueKind.Number && element.TryGetInt64(out value);
        }

        private static bool TryReadBool(JsonElement element, out bool value)
        {
            value = element.ValueKind == JsonValueKind.True;
            return element.ValueKind is JsonValueKind.True or JsonValueKind.False;
        }

        private static bool TryReadString(JsonElement element, out string value)
        {
            value = element.ValueKind == JsonValueKind.String ? element.GetString()! : "";
            return element.ValueKind == JsonValueKind.String;
        }

        // Kept in UTC, the only offset Npgsql writes to a timestamptz column.
        private static bool TryReadTimestamp(JsonElement element, out DateTimeOffset value)
        {
            value = default;
            if (element.ValueKind != JsonValueKind.String
                || !DateTimeOffset.TryParseExact(element.GetString(), Rfc3339, CultureInfo.InvariantCulture,
                    DateTimeStyles.AssumeUniversal, out var parsed))
            {
                return false;
            }
            value = parsed.ToUniversalTime();
            return true;
        }
    }
}
