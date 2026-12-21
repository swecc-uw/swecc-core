using System.Text;

namespace Knowledge.Tests;

public class EventParserTests
{
    internal const string BotMessage = """
        {"discord_id": 4410, "channel_id": 88421, "content": "got my invite 9 days after",
        "event_type": "message", "message_id": 1295550012345, "created_at": "2026-10-14T21:07:44+00:00",
        "parent_channel_id": null, "reply_to_id": null, "author_is_bot": false, "author_verified": true,
        "author_joined_at": "2025-09-01T00:00:00+00:00"}
        """;

    [Theory]
    [InlineData(BotMessage, "message")]
    [InlineData("""{"message_id": 1, "channel_id": 2, "content": "9 days", "edited_at": "2026-10-14T22:00:00+00:00", "event_type": "message_edit"}""", "message_edit")]
    [InlineData("""{"message_id": 1, "channel_id": 2, "event_type": "message_delete"}""", "message_delete")]
    [InlineData("""{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00", "event_type": "knowledge_opt_out"}""", "knowledge_opt_out")]
    [InlineData("""{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44Z", "event_type": "knowledge_opt_in"}""", "knowledge_opt_in")]
    [InlineData("""{"discord_id": 4410, "event_type": "member_leave"}""", "member_leave")]
    public void BotPayloadsBecomeEvents(string body, string eventType) =>
        Assert.Equal(eventType, Parse(body).Type);

    [Fact]
    public void IdsAndTimesAreRead()
    {
        var message = Assert.IsType<MessageCreated>(Parse(BotMessage));
        Assert.Equal(1295550012345, message.MessageId);
        Assert.Equal(4410, message.AuthorId);
        Assert.Null(message.ParentChannelId);
        Assert.Equal(new DateTimeOffset(2026, 10, 14, 21, 7, 44, TimeSpan.Zero), message.CreatedAt);
    }

    public static TheoryData<string, string> Untrusted => new()
    {
        { "message from a bot that predates the new fields",
            """{"discord_id": 4410, "channel_id": 88421, "content": "hi", "event_type": "message"}""" },
        { "unrelated event type", ReplaceFirst(BotMessage, "\"message\"", "\"reaction_add\"") },
        { "timestamp without a zone", ReplaceFirst(BotMessage, "21:07:44+00:00", "21:07:44") },
        { "opt-out that names no member", """{"event_type": "knowledge_opt_out"}""" },
        { "not an object", "[1, 2]" },
        { "not JSON", "{" },
    };

    [Theory]
    [MemberData(nameof(Untrusted))]
    public void PayloadsTheServiceCannotTrustAreRejected(string why, string body)
    {
        _ = why; // names the case in the test report
        Assert.Throws<MalformedEventException>(() => Parse(body));
    }

    [Fact]
    public void RejectionListsEveryProblem()
    {
        var rejected = Assert.Throws<MalformedEventException>(() => Parse("""{"event_type": "message_delete", "channel_id": "2"}"""));
        Assert.Equal(["message_id: missing", "channel_id: wrong type"], rejected.Problems);
    }

    private static Event Parse(string body) => EventParser.Parse(Encoding.UTF8.GetBytes(body));

    private static string ReplaceFirst(string text, string find, string replace)
    {
        var at = text.IndexOf(find, StringComparison.Ordinal);
        return string.Concat(text.AsSpan(0, at), replace, text.AsSpan(at + find.Length));
    }
}

public class CapturePolicyTests
{
    private static readonly DateTimeOffset Posted = new(2026, 10, 14, 21, 7, 44, TimeSpan.Zero);

    private static readonly CapturePolicy Policy =
        new(new HashSet<long> { 88421 }, MinimumMembership: TimeSpan.FromDays(7), OptInWait: TimeSpan.FromHours(24));

    private static readonly MessageCreated Eligible = new(
        MessageId: 1, ChannelId: 88421, ParentChannelId: null, ReplyToId: null, AuthorId: 4410,
        AuthorIsBot: false, AuthorVerified: true, AuthorJoinedAt: Posted.AddDays(-400), Content: "hello",
        CreatedAt: Posted);

    [Fact]
    public void JudgesInOrder()
    {
        Assert.Equal(Verdict.Eligible, Policy.Judge(Eligible));
        Assert.Equal(Verdict.ChannelNotWatched, Policy.Judge(Eligible with { ChannelId = 5, AuthorIsBot = true }));
        Assert.Equal(Verdict.AuthorIsBot, Policy.Judge(Eligible with { AuthorIsBot = true, AuthorVerified = false }));
        Assert.Equal(Verdict.AuthorNotVerified, Policy.Judge(Eligible with { AuthorVerified = false, Content = "" }));
        Assert.Equal(Verdict.AuthorTooNew, Policy.Judge(Eligible with { AuthorJoinedAt = Posted.AddDays(-2), Content = "" }));
        Assert.Equal(Verdict.EmptyContent, Policy.Judge(Eligible with { Content = "  \n" }));
    }

    [Fact]
    public void ThreadUnderAWatchedChannelIsWatched() =>
        Assert.Equal(Verdict.Eligible, Policy.Judge(Eligible with { ChannelId = 5, ParentChannelId = 88421 }));

    [Fact]
    public void UnknownJoinDateIsTooNew() =>
        Assert.Equal(Verdict.AuthorTooNew, Policy.Judge(Eligible with { AuthorJoinedAt = null }));

    [Fact]
    public void VerdictsAreLoggedInPythonsWords() =>
        Assert.Equal("author_opted_out", Verdict.AuthorOptedOut.LogName());
}
