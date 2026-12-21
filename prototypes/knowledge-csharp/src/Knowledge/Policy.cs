namespace Knowledge;

internal enum Verdict
{
    Eligible,
    ChannelNotWatched,
    AuthorIsBot,
    AuthorNotVerified,
    AuthorTooNew,
    EmptyContent,
    AuthorOptedOut,
}

internal sealed record CapturePolicy(IReadOnlySet<long> WatchedChannels, TimeSpan MinimumMembership, TimeSpan OptInWait)
{
    public Verdict Judge(MessageCreated message)
    {
        if (!Watches(message))
        {
            return Verdict.ChannelNotWatched;
        }
        if (message.AuthorIsBot)
        {
            return Verdict.AuthorIsBot;
        }
        if (!message.AuthorVerified)
        {
            return Verdict.AuthorNotVerified;
        }
        if (!MemberLongEnough(message))
        {
            return Verdict.AuthorTooNew;
        }
        if (string.IsNullOrWhiteSpace(message.Content))
        {
            return Verdict.EmptyContent;
        }
        return Verdict.Eligible;
    }

    private bool Watches(MessageCreated message) =>
        WatchedChannels.Contains(message.ChannelId)
        || (message.ParentChannelId is { } parent && WatchedChannels.Contains(parent));

    private bool MemberLongEnough(MessageCreated message) =>
        message.AuthorJoinedAt is { } joined && message.CreatedAt - joined >= MinimumMembership;
}

internal static class VerdictNames
{
    /// <summary>The name the Python service logs for this verdict.</summary>
    public static string LogName(this Verdict verdict) => verdict switch
    {
        Verdict.Eligible => "eligible",
        Verdict.ChannelNotWatched => "channel_not_watched",
        Verdict.AuthorIsBot => "author_is_bot",
        Verdict.AuthorNotVerified => "author_not_verified",
        Verdict.AuthorTooNew => "author_too_new",
        Verdict.EmptyContent => "empty_content",
        Verdict.AuthorOptedOut => "author_opted_out",
        _ => throw new ArgumentOutOfRangeException(nameof(verdict), verdict, null),
    };
}
