use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use async_rs::Runtime;
use futures_lite::StreamExt;
use lapin::message::Delivery;
use lapin::options::{
    BasicAckOptions, BasicConsumeOptions, BasicNackOptions, BasicQosOptions, BasicRejectOptions,
    ExchangeDeclareOptions, QueueBindOptions, QueueDeclareOptions,
};
use lapin::types::FieldTable;
use lapin::{Connection, ConnectionProperties, ExchangeKind};
use tracing::{error, info, warn};

use crate::capture::CaptureService;
use crate::events::Event;

const EXCHANGE: &str = "swecc-bot-exchange";
const QUEUE: &str = "knowledge.discord-message";
const ROUTING_KEYS: [&str; 6] = [
    "discord.message",
    "discord.message.edit",
    "discord.message.delete",
    "discord.knowledge.opt_out",
    "discord.knowledge.opt_in",
    "discord.member.leave",
];

pub struct Consumer {
    pub url: String,
    pub capture: CaptureService,
    pub retry_delay: Duration,
    pub connected: AtomicBool,
}

impl Consumer {
    /// Consumes forever. Each lost connection starts a new session after
    /// `retry_delay`, which also declares the queue and bindings again.
    pub async fn run(&self) {
        loop {
            let ended = self.session().await;
            self.connected.store(false, Ordering::Relaxed);
            warn!(error = ?ended.err(), "lost RabbitMQ, reconnecting");
            tokio::time::sleep(self.retry_delay).await;
        }
    }

    async fn session(&self) -> lapin::Result<()> {
        let connection = Connection::connect_with_runtime(
            &self.url,
            ConnectionProperties::default(),
            Runtime::tokio_current(),
        )
        .await?;
        let channel = connection.create_channel().await?;
        channel.basic_qos(1, BasicQosOptions::default()).await?;
        channel
            .exchange_declare(
                EXCHANGE.into(),
                ExchangeKind::Topic,
                ExchangeDeclareOptions::default(),
                FieldTable::default(),
            )
            .await?;
        channel
            .queue_declare(QUEUE.into(), QueueDeclareOptions::durable(), FieldTable::default())
            .await?;
        for key in ROUTING_KEYS {
            channel
                .queue_bind(
                    QUEUE.into(),
                    EXCHANGE.into(),
                    key.into(),
                    QueueBindOptions::default(),
                    FieldTable::default(),
                )
                .await?;
        }
        let mut deliveries = channel
            .basic_consume(
                QUEUE.into(),
                "".into(),
                BasicConsumeOptions::default(),
                FieldTable::default(),
            )
            .await?;
        self.connected.store(true, Ordering::Relaxed);
        info!("consuming {} from {EXCHANGE}", ROUTING_KEYS.join(", "));
        while let Some(delivery) = deliveries.next().await {
            self.on_delivery(delivery?).await?;
        }
        Ok(())
    }

    async fn on_delivery(&self, delivery: Delivery) -> lapin::Result<()> {
        let event = match Event::parse(&delivery.data) {
            Ok(event) => event,
            Err(problem) => {
                // serde_json errors name the field and position, never the content.
                warn!("dropping malformed event: {problem}");
                delivery.reject(BasicRejectOptions { requeue: false }).await?;
                return Ok(());
            }
        };
        let (event_type, subject) = (event.event_type(), event.subject());
        match self.capture.handle(&event).await {
            Ok(outcome) => {
                info!("{event_type} for {subject}: {outcome}");
                delivery.ack(BasicAckOptions::default()).await?;
            }
            Err(problem) => {
                error!("could not apply {event_type} for {subject}: {problem}");
                tokio::time::sleep(self.retry_delay).await;
                delivery.nack(BasicNackOptions { requeue: true, ..Default::default() }).await?;
            }
        }
        Ok(())
    }
}
