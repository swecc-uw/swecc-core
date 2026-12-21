namespace Knowledge;

/// <summary>Applies one event and describes what happened, in the same words the Python service logs.</summary>
internal sealed class CaptureService(CapturePolicy policy, MessageStore store)
{
    public async Task<string> HandleAsync(Event @event, CancellationToken cancellation) => @event switch
    {
        MessageCreated message => await CreateAsync(message, cancellation),
        MessageEdited edit => await store.EditAsync(edit, cancellation) ? "edited" : "edit_ignored",
        MessageDeleted delete => await store.DeleteAsync(delete.MessageId, cancellation) ? "deleted" : "delete_ignored",
        MemberOptedOut optOut =>
            $"opted_out, removed {await store.OptOutAsync(optOut.AuthorId, optOut.RequestedAt, cancellation)} messages",
        MemberOptedIn optIn =>
            (await store.OptInAsync(optIn.AuthorId, optIn.RequestedAt, policy.OptInWait, cancellation)).LogName(),
        MemberLeft left => $"left_server, removed {await store.DeleteByAuthorAsync(left.AuthorId, cancellation)} messages",
        _ => throw new ArgumentOutOfRangeException(nameof(@event), @event.Type, "no handler for this event"),
    };

    private async Task<string> CreateAsync(MessageCreated message, CancellationToken cancellation)
    {
        var verdict = policy.Judge(message);
        if (verdict == Verdict.Eligible && await store.IsOptedOutAsync(message.AuthorId, cancellation))
        {
            verdict = Verdict.AuthorOptedOut;
        }
        if (verdict != Verdict.Eligible)
        {
            return $"skipped ({verdict.LogName()})";
        }
        return await store.InsertAsync(message, cancellation) ? "stored" : "already_stored";
    }
}
