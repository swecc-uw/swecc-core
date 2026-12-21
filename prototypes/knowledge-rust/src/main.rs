//! Prototype of services/knowledge in Rust: the same events, policy, SQL and
//! /health reply. Migrations and the admin CLI stay in the Python service.

mod capture;
mod consumer;
mod events;
mod policy;
mod store;

use std::collections::HashSet;
use std::env;
use std::error::Error;
use std::str::FromStr;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use axum::{Json, Router, routing::get};
use chrono::TimeDelta;
use serde_json::json;
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio::signal::unix::{SignalKind, signal};

use crate::capture::CaptureService;
use crate::consumer::Consumer;
use crate::policy::CapturePolicy;
use crate::store::MessageStore;

fn setting<T: FromStr>(key: &str, fallback: &str) -> Result<T, String>
where
    T::Err: std::fmt::Display,
{
    let value = env::var(key).unwrap_or_else(|_| fallback.to_owned());
    value.parse().map_err(|problem| format!("{key}: {problem}"))
}

fn text(key: &str, fallback: &str) -> String {
    env::var(key).unwrap_or_else(|_| fallback.to_owned())
}

fn watched_channels() -> Result<HashSet<i64>, String> {
    text("KNOWLEDGE_CHANNEL_IDS", "")
        .split(',')
        .filter(|part| !part.trim().is_empty())
        .map(|part| part.trim().parse().map_err(|e| format!("KNOWLEDGE_CHANNEL_IDS: {e}")))
        .collect()
}

fn amqp_url() -> Result<String, String> {
    Ok(format!(
        "amqp://{}:{}@{}:{}/{}",
        urlencoding::encode(&text("KNOWLEDGE_RABBIT_USER", "guest")),
        urlencoding::encode(&text("KNOWLEDGE_RABBIT_PASS", "guest")),
        text("RABBIT_HOST", "swecc-rabbitmq-instance"),
        setting::<u16>("RABBIT_PORT", "5672")?,
        urlencoding::encode(&text("RABBIT_VHOST", "/")),
    ))
}

async fn shutdown_signal() {
    let mut terminate = signal(SignalKind::terminate()).expect("SIGTERM handler");
    tokio::select! {
        _ = terminate.recv() => {}
        _ = tokio::signal::ctrl_c() => {}
    }
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn Error>> {
    tracing_subscriber::fmt().with_ansi(false).init();

    let watched = watched_channels()?;
    let watched_count = watched.len();
    let policy = CapturePolicy {
        watched_channels: watched,
        minimum_membership: TimeDelta::days(setting("KNOWLEDGE_MINIMUM_MEMBERSHIP_DAYS", "7")?),
        opt_in_wait: TimeDelta::hours(setting("KNOWLEDGE_OPT_IN_WAIT_HOURS", "24")?),
    };
    let database = PgConnectOptions::new()
        .host(&text("DB_HOST", "swecc-db-instance"))
        .port(setting("DB_PORT", "5432")?)
        .database(&text("DB_NAME", "swecc"))
        .username(&text("DB_USER", "swecc"))
        .password(&text("DB_PASSWORD", "swecc_dev_password"));
    let pool = PgPoolOptions::new().connect_lazy_with(database);

    let consumer = Arc::new(Consumer {
        url: amqp_url()?,
        capture: CaptureService { policy, store: MessageStore { pool } },
        retry_delay: Duration::from_secs(1),
        connected: AtomicBool::new(false),
    });
    let consuming = tokio::spawn({
        let consumer = consumer.clone();
        async move { consumer.run().await }
    });

    let health = get(move || async move {
        Json(json!({
            "consumer_connected": consumer.connected.load(Ordering::Relaxed),
            "watched_channels": watched_count,
        }))
    });
    let listener = tokio::net::TcpListener::bind("0.0.0.0:8012").await?;
    axum::serve(listener, Router::new().route("/health", health))
        .with_graceful_shutdown(shutdown_signal())
        .await?;
    // An event cut off here is rolled back and redelivered, and every handler is idempotent.
    consuming.abort();
    Ok(())
}
