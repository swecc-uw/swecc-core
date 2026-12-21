use std::collections::HashSet;

use chrono::TimeDelta;

use crate::events::MessageCreated;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    Eligible,
    ChannelNotWatched,
    AuthorIsBot,
    AuthorNotVerified,
    AuthorTooNew,
    EmptyContent,
    AuthorOptedOut,
}

impl Verdict {
    pub fn as_str(self) -> &'static str {
        match self {
            Verdict::Eligible => "eligible",
            Verdict::ChannelNotWatched => "channel_not_watched",
            Verdict::AuthorIsBot => "author_is_bot",
            Verdict::AuthorNotVerified => "author_not_verified",
            Verdict::AuthorTooNew => "author_too_new",
            Verdict::EmptyContent => "empty_content",
            Verdict::AuthorOptedOut => "author_opted_out",
        }
    }
}

pub struct CapturePolicy {
    pub watched_channels: HashSet<i64>,
    pub minimum_membership: TimeDelta,
    pub opt_in_wait: TimeDelta,
}

impl CapturePolicy {
    pub fn judge(&self, event: &MessageCreated) -> Verdict {
        if !self.watches(event) {
            Verdict::ChannelNotWatched
        } else if event.author_is_bot {
            Verdict::AuthorIsBot
        } else if !event.author_verified {
            Verdict::AuthorNotVerified
        } else if !self.member_long_enough(event) {
            Verdict::AuthorTooNew
        } else if event.content.trim().is_empty() {
            Verdict::EmptyContent
        } else {
            Verdict::Eligible
        }
    }

    fn watches(&self, event: &MessageCreated) -> bool {
        self.watched_channels.contains(&event.channel_id)
            || event.parent_channel_id.is_some_and(|parent| self.watched_channels.contains(&parent))
    }

    fn member_long_enough(&self, event: &MessageCreated) -> bool {
        event
            .author_joined_at
            .is_some_and(|joined| event.created_at - joined >= self.minimum_membership)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::events::{Event, tests::BOT_MESSAGE};

    fn eligible() -> MessageCreated {
        match Event::parse(BOT_MESSAGE.as_bytes()).unwrap() {
            Event::Message(message) => message,
            other => panic!("unexpected {other:?}"),
        }
    }

    fn judge(edit: impl FnOnce(&mut MessageCreated)) -> Verdict {
        let policy = CapturePolicy {
            watched_channels: HashSet::from([88421]),
            minimum_membership: TimeDelta::days(7),
            opt_in_wait: TimeDelta::hours(24),
        };
        let mut event = eligible();
        edit(&mut event);
        policy.judge(&event)
    }

    #[test]
    fn judges_in_order() {
        assert_eq!(judge(|_| ()), Verdict::Eligible);
        assert_eq!(judge(|e| e.channel_id = 5), Verdict::ChannelNotWatched);
        assert_eq!(judge(|e| e.author_is_bot = true), Verdict::AuthorIsBot);
        assert_eq!(judge(|e| e.author_verified = false), Verdict::AuthorNotVerified);
        assert_eq!(
            judge(|e| e.author_joined_at = Some(e.created_at - TimeDelta::days(2))),
            Verdict::AuthorTooNew
        );
        assert_eq!(judge(|e| e.author_joined_at = None), Verdict::AuthorTooNew);
        assert_eq!(judge(|e| e.content = "  \n".into()), Verdict::EmptyContent);
    }

    #[test]
    fn thread_under_a_watched_channel_is_eligible() {
        let verdict = judge(|e| {
            e.channel_id = 5;
            e.parent_channel_id = Some(88421);
        });
        assert_eq!(verdict, Verdict::Eligible);
    }
}
