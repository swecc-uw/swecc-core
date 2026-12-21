use crate::events::{Event, MessageCreated};
use crate::policy::{CapturePolicy, Verdict};
use crate::store::{MessageStore, OptInResult};

/// Applies one event and describes what happened, in the same words the
/// Python service logs.
pub struct CaptureService {
    pub policy: CapturePolicy,
    pub store: MessageStore,
}

impl CaptureService {
    pub async fn handle(&self, event: &Event) -> sqlx::Result<String> {
        let outcome = match event {
            Event::Message(e) => return self.create(e).await,
            Event::MessageEdit(e) => either(self.store.edit(e).await?, "edited", "edit_ignored"),
            Event::MessageDelete(e) => {
                either(self.store.delete(e.message_id).await?, "deleted", "delete_ignored")
            }
            Event::KnowledgeOptOut(e) => {
                let removed = self.store.opt_out(e.author_id, e.requested_at).await?;
                return Ok(format!("opted_out, removed {removed} messages"));
            }
            Event::KnowledgeOptIn(e) => {
                let wait = self.policy.opt_in_wait;
                match self.store.opt_in(e.author_id, e.requested_at, wait).await? {
                    OptInResult::OptedIn => "opted_in",
                    OptInResult::NotOptedOut => "opt_in_ignored",
                    OptInResult::TooSoon => "opt_in_too_soon",
                }
            }
            Event::MemberLeave(e) => {
                let removed = self.store.delete_by_author(e.author_id).await?;
                return Ok(format!("left_server, removed {removed} messages"));
            }
        };
        Ok(outcome.to_owned())
    }

    async fn create(&self, event: &MessageCreated) -> sqlx::Result<String> {
        let mut verdict = self.policy.judge(event);
        if verdict == Verdict::Eligible && self.store.is_opted_out(event.author_id).await? {
            verdict = Verdict::AuthorOptedOut;
        }
        if verdict != Verdict::Eligible {
            return Ok(format!("skipped ({})", verdict.as_str()));
        }
        let stored = self.store.insert(event).await?;
        Ok(either(stored, "stored", "already_stored").to_owned())
    }
}

fn either(condition: bool, yes: &'static str, no: &'static str) -> &'static str {
    if condition { yes } else { no }
}
