import os


class BotContext:
    def __init__(self):
        self.ephemeral = True
        self.token = os.getenv("DISCORD_TOKEN")
        self.swecc_server = int(os.getenv("SWECC_SERVER", "0"))

        self.admin_channel = int(os.getenv("ADMIN_CHANNEL", "0"))
        self.transcripts_channel = int(os.getenv("TRANSCRIPTS_CHANNEL", "0"))
        self.resume_channel = int(os.getenv("SWECC_RESUME_CHANNEL", "0"))
        self.reading_group_channel = int(os.getenv("READING_GROUP_CHANNEL", "0"))

        self.cohort_category_id = int(os.getenv("COHORT_CATEGORY_ID", "0"))

        self.verified_role_id = int(os.getenv("VERIFIED_ROLE_ID", "0"))
        self.officer_role_id = int(os.getenv("OFFICER_ROLE_ID", "0"))
        self.verified_email_role_id = int(os.getenv("VERIFIED_EMAIL_ROLE_ID", "0"))

        self.knowledge_command_cooldown_seconds = int(
            os.getenv("KNOWLEDGE_COMMAND_COOLDOWN_SECONDS", "600")
        )
        self.knowledge_opt_in_wait_hours = int(os.getenv("KNOWLEDGE_OPT_IN_WAIT_HOURS", "24"))
        self.knowledge_api_url = os.getenv("KNOWLEDGE_API_URL", "http://knowledge:8012").rstrip("/")
        self.knowledge_url = os.getenv("KNOWLEDGE_URL", "http://swecc-knowledge:8012")

        self.prefix = os.getenv("PREFIX_COMMAND")
        self.badwords = [
            "ticket",
            "free.*macbook",
            "macbook.*free",
            "\$",
            "seat.*section",
            "help.*offer",
            "lumen field",
            "personal assistant",
            "run(ning)?.*errands",
            "free.*gift.*card",
            "free.*visa",
            "free.*paypal",
            "work.*from.*home",
            "earn.*money.*fast",
            "crypto.*investment",
            "make.*money.*online",
            "air*free",
            "@everyone",
            "moving overseas",
            "give everything.*away",
            "first-come, first-served",
            "hollywood mirror",
            "dm me for photos",
            "phone or imessage",
            "family emergency",
            "no longer able to attend",
            "climate pledge",
            "not a bot",
            r"take all \d+ or just a pair",
            "serious accident",
        ]
        self.do_not_timeout = set()

    async def log(self, ctx, message):
        channel = ctx.guild.get_channel(self.transcripts_channel)
        await channel.send(message)
