use chrono::{DateTime, Utc};
use serde::{Deserialize, Deserializer};

/// One message the bot published to swecc-bot-exchange. Unknown event types,
/// missing fields and timestamps without a zone all fail to deserialize.
#[derive(Debug, Deserialize)]
#[serde(tag = "event_type", rename_all = "snake_case")]
pub enum Event {
    Message(MessageCreated),
    MessageEdit(MessageEdited),
    MessageDelete(MessageDeleted),
    KnowledgeOptOut(MemberRequest),
    KnowledgeOptIn(MemberRequest),
    MemberLeave(MemberLeft),
}

#[derive(Debug, Clone, Deserialize)]
pub struct MessageCreated {
    pub message_id: i64,
    pub channel_id: i64,
    #[serde(deserialize_with = "nullable")]
    pub parent_channel_id: Option<i64>,
    #[serde(deserialize_with = "nullable")]
    pub reply_to_id: Option<i64>,
    #[serde(rename = "discord_id")]
    pub author_id: i64,
    pub author_is_bot: bool,
    pub author_verified: bool,
    #[serde(deserialize_with = "nullable")]
    pub author_joined_at: Option<DateTime<Utc>>,
    pub content: String,
    pub created_at: DateTime<Utc>,
}

#[derive(Debug, Deserialize)]
pub struct MessageEdited {
    pub message_id: i64,
    #[allow(dead_code)] // required in the payload, not needed to apply it
    pub channel_id: i64,
    pub content: String,
    pub edited_at: DateTime<Utc>,
}

#[derive(Debug, Deserialize)]
pub struct MessageDeleted {
    pub message_id: i64,
    #[allow(dead_code)] // required in the payload, not needed to apply it
    pub channel_id: i64,
}

#[derive(Debug, Deserialize)]
pub struct MemberRequest {
    #[serde(rename = "discord_id")]
    pub author_id: i64,
    pub requested_at: DateTime<Utc>,
}

#[derive(Debug, Deserialize)]
pub struct MemberLeft {
    #[serde(rename = "discord_id")]
    pub author_id: i64,
}

/// Serde lets a missing key stand for `None`. Going through this function
/// keeps the key required: a bot too old to send it is not trusted.
fn nullable<'de, D: Deserializer<'de>, T: Deserialize<'de>>(d: D) -> Result<Option<T>, D::Error> {
    Option::deserialize(d)
}

impl Event {
    pub fn parse(body: &[u8]) -> Result<Self, serde_json::Error> {
        serde_json::from_slice(body)
    }

    pub fn event_type(&self) -> &'static str {
        match self {
            Event::Message(_) => "message",
            Event::MessageEdit(_) => "message_edit",
            Event::MessageDelete(_) => "message_delete",
            Event::KnowledgeOptOut(_) => "knowledge_opt_out",
            Event::KnowledgeOptIn(_) => "knowledge_opt_in",
            Event::MemberLeave(_) => "member_leave",
        }
    }

    pub fn subject(&self) -> String {
        match self {
            Event::Message(e) => format!("message {}", e.message_id),
            Event::MessageEdit(e) => format!("message {}", e.message_id),
            Event::MessageDelete(e) => format!("message {}", e.message_id),
            Event::KnowledgeOptOut(e) | Event::KnowledgeOptIn(e) => {
                format!("member {}", e.author_id)
            }
            Event::MemberLeave(e) => format!("member {}", e.author_id),
        }
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    pub const BOT_MESSAGE: &str = r#"{"discord_id": 4410, "channel_id": 88421,
        "content": "got my invite 9 days after", "event_type": "message",
        "message_id": 1295550012345, "created_at": "2026-10-14T21:07:44+00:00",
        "parent_channel_id": null, "reply_to_id": null, "author_is_bot": false,
        "author_verified": true, "author_joined_at": "2025-09-01T00:00:00+00:00"}"#;

    #[test]
    fn bot_payloads_become_events() {
        let payloads = [
            (BOT_MESSAGE, "message"),
            (
                r#"{"message_id": 1, "channel_id": 2, "content": "9 days",
                    "edited_at": "2026-10-14T22:00:00+00:00", "event_type": "message_edit"}"#,
                "message_edit",
            ),
            (
                r#"{"message_id": 1, "channel_id": 2, "event_type": "message_delete"}"#,
                "message_delete",
            ),
            (
                r#"{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00",
                    "event_type": "knowledge_opt_out"}"#,
                "knowledge_opt_out",
            ),
            (
                r#"{"discord_id": 4410, "requested_at": "2026-10-14T22:07:44+00:00",
                    "event_type": "knowledge_opt_in"}"#,
                "knowledge_opt_in",
            ),
            (r#"{"discord_id": 4410, "event_type": "member_leave"}"#, "member_leave"),
        ];
        for (body, event_type) in payloads {
            let event = Event::parse(body.as_bytes()).expect(event_type);
            assert_eq!(event.event_type(), event_type);
        }
        let Event::Message(message) = Event::parse(BOT_MESSAGE.as_bytes()).unwrap() else {
            panic!("not a created event");
        };
        assert_eq!((message.message_id, message.author_id), (1295550012345, 4410));
        assert_eq!(message.parent_channel_id, None);
    }

    #[test]
    fn payloads_the_service_cannot_trust_are_rejected() {
        let payloads = [
            (
                "message from a bot that predates the new fields",
                r#"{"discord_id": 4410, "channel_id": 88421, "content": "hi", "event_type": "message"}"#.to_owned(),
            ),
            ("unrelated event type", BOT_MESSAGE.replacen(r#""message""#, r#""reaction_add""#, 1)),
            ("timestamp without a zone", BOT_MESSAGE.replacen("21:07:44+00:00", "21:07:44", 1)),
            ("opt-out that names no member", r#"{"event_type": "knowledge_opt_out"}"#.to_owned()),
            ("not an object", "[1, 2]".to_owned()),
        ];
        for (name, body) in payloads {
            assert!(Event::parse(body.as_bytes()).is_err(), "{name} was accepted");
        }
    }
}
