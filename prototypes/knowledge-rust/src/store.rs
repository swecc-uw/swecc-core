use chrono::{DateTime, TimeDelta, Utc};
use sqlx::PgPool;

use crate::events::{MessageCreated, MessageEdited};

pub enum OptInResult {
    OptedIn,
    NotOptedOut,
    TooSoon,
}

/// Reads and writes the knowledge schema. The schema itself is still owned by
/// the Alembic migrations in services/knowledge.
pub struct MessageStore {
    pub pool: PgPool,
}

impl MessageStore {
    pub async fn insert(&self, e: &MessageCreated) -> sqlx::Result<bool> {
        let done = sqlx::query(
            "INSERT INTO knowledge.message
                (message_id, channel_id, parent_channel_id, reply_to_id, author_id, content, created_at)
             VALUES ($1, $2, $3, $4, $5, $6, $7)
             ON CONFLICT (message_id) DO NOTHING",
        )
        .bind(e.message_id)
        .bind(e.channel_id)
        .bind(e.parent_channel_id)
        .bind(e.reply_to_id)
        .bind(e.author_id)
        .bind(&e.content)
        .bind(e.created_at)
        .execute(&self.pool)
        .await?;
        Ok(done.rows_affected() == 1)
    }

    pub async fn edit(&self, e: &MessageEdited) -> sqlx::Result<bool> {
        let done = sqlx::query(
            "UPDATE knowledge.message SET content = $2, edited_at = $3
             WHERE message_id = $1 AND (edited_at IS NULL OR edited_at < $3)",
        )
        .bind(e.message_id)
        .bind(&e.content)
        .bind(e.edited_at)
        .execute(&self.pool)
        .await?;
        Ok(done.rows_affected() == 1)
    }

    pub async fn delete(&self, message_id: i64) -> sqlx::Result<bool> {
        let done = sqlx::query("DELETE FROM knowledge.message WHERE message_id = $1")
            .bind(message_id)
            .execute(&self.pool)
            .await?;
        Ok(done.rows_affected() == 1)
    }

    pub async fn delete_by_author(&self, author_id: i64) -> sqlx::Result<u64> {
        let done = sqlx::query("DELETE FROM knowledge.message WHERE author_id = $1")
            .bind(author_id)
            .execute(&self.pool)
            .await?;
        Ok(done.rows_affected())
    }

    /// Records the opt-out and purges the member's messages in one transaction.
    pub async fn opt_out(&self, author_id: i64, at: DateTime<Utc>) -> sqlx::Result<u64> {
        let mut tx = self.pool.begin().await?;
        sqlx::query(
            "INSERT INTO knowledge.opt_out (author_id, opted_out_at) VALUES ($1, $2)
             ON CONFLICT (author_id) DO NOTHING",
        )
        .bind(author_id)
        .bind(at)
        .execute(&mut *tx)
        .await?;
        let purged = sqlx::query("DELETE FROM knowledge.message WHERE author_id = $1")
            .bind(author_id)
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        Ok(purged.rows_affected())
    }

    pub async fn opt_in(
        &self,
        author_id: i64,
        at: DateTime<Utc>,
        wait: TimeDelta,
    ) -> sqlx::Result<OptInResult> {
        let mut tx = self.pool.begin().await?;
        let opted_out_at: Option<DateTime<Utc>> = sqlx::query_scalar(
            "SELECT opted_out_at FROM knowledge.opt_out WHERE author_id = $1 FOR UPDATE",
        )
        .bind(author_id)
        .fetch_optional(&mut *tx)
        .await?;
        let Some(opted_out_at) = opted_out_at else {
            return Ok(OptInResult::NotOptedOut);
        };
        if at - opted_out_at < wait {
            return Ok(OptInResult::TooSoon);
        }
        sqlx::query("DELETE FROM knowledge.opt_out WHERE author_id = $1")
            .bind(author_id)
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        Ok(OptInResult::OptedIn)
    }

    pub async fn is_opted_out(&self, author_id: i64) -> sqlx::Result<bool> {
        sqlx::query_scalar("SELECT EXISTS (SELECT 1 FROM knowledge.opt_out WHERE author_id = $1)")
            .bind(author_id)
            .fetch_one(&self.pool)
            .await
    }
}
