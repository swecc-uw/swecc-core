package swecc.knowledge;

import swecc.knowledge.CapturePolicy.Verdict;
import swecc.knowledge.Event.MemberLeft;
import swecc.knowledge.Event.MemberOptedIn;
import swecc.knowledge.Event.MemberOptedOut;
import swecc.knowledge.Event.MessageCreated;
import swecc.knowledge.Event.MessageDeleted;
import swecc.knowledge.Event.MessageEdited;

import java.sql.SQLException;

/** Applies one event and describes what happened, in the same words the Python service logs. */
public record CaptureService(CapturePolicy policy, MessageStore store) {

    public String handle(Event event) throws SQLException {
        return switch (event) {
            case MessageCreated message -> create(message);
            case MessageEdited edit -> store.edit(edit) ? "edited" : "edit_ignored";
            case MessageDeleted delete ->
                    store.delete(delete.messageId()) ? "deleted" : "delete_ignored";
            case MemberOptedOut optOut ->
                    "opted_out, removed %d messages"
                            .formatted(store.optOut(optOut.authorId(), optOut.requestedAt()));
            case MemberOptedIn optIn ->
                    store.optIn(optIn.authorId(), optIn.requestedAt(), policy.optInWait()).label();
            case MemberLeft left ->
                    "left_server, removed %d messages"
                            .formatted(store.deleteByAuthor(left.authorId()));
        };
    }

    private String create(MessageCreated message) throws SQLException {
        Verdict verdict = policy.judge(message);
        if (verdict == Verdict.ELIGIBLE && store.isOptedOut(message.authorId())) {
            verdict = Verdict.AUTHOR_OPTED_OUT;
        }
        if (verdict != Verdict.ELIGIBLE) {
            return "skipped (%s)".formatted(verdict.label());
        }
        return store.insert(message) ? "stored" : "already_stored";
    }
}
