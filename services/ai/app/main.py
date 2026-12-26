import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, Response
from fastapi import status as APIStatus
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .config import settings
from .llm.context import ContextManager
from .llm.message import Message
from .llm.openrouter import OpenRouter
from .mq import consumers, initialize_rabbitmq, producers, shutdown_rabbitmq
from .polling import PollingRequest, Status, generate_request_id

# Discord bot chat. Resume review still calls Gemini from mq/consumers.py.
client = OpenRouter()
# Answers for the knowledge service's /ask. The default did best on
# the knowledge evals and never repeated a member's name or address;
# KNOWLEDGE_MODEL overrides it. It is deliberately not the bot chat's free
# pool, whose providers may keep prompts. A low temperature keeps the answer
# on the quoted messages. Minimal reasoning leaves room for the reply: with the
# chat's token budget, a quarter of the hard eval cases were cut off. The evals
# use the same settings (services/knowledge/evals/openrouter.py).
DEFAULT_KNOWLEDGE_MODEL = "meta/muse-ember-1.1"
knowledge_client = OpenRouter(
    model_name=os.getenv("KNOWLEDGE_MODEL") or DEFAULT_KNOWLEDGE_MODEL,
    temperature=0.2,
    reasoning_effort="minimal",
)
ctx = ContextManager()

waiting_requests: dict[str, PollingRequest] = {}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Perform startup tasks here
    await initialize_rabbitmq(asyncio.get_event_loop())
    yield
    # Perform shutdown tasks here
    await shutdown_rabbitmq()


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ConfigRequest(BaseModel):
    max_context_length: int
    context_invalidation_time_seconds: int
    system_instruction: str


@app.get("/test")
async def test():
    await producers.finish_review({"feedback": "This is a test feedback", "key": "1-1-test.pdf"})
    return {"message": "Hello, World!"}


# Register an inference user with the given key
# If context already exists, it won't change at all
# Users should call this route before making any completions
@app.post("/inference/{key}/config")
def config(key: str, config: ConfigRequest):
    if not key in ctx.context_configs:
        ctx.add_context_config(key, **config.model_dump())
    return {"config": ctx.context_configs[key]}


class CompleteRequest(BaseModel):
    message: str
    metadata: dict
    needs_context: bool = True
    # Policy chosen by the caller from its own authorization check.
    system_instruction: Optional[str] = None


def format_message(message: CompleteRequest) -> str:
    return message.message


def resolve_system_instruction(key: str, message: CompleteRequest) -> str:
    base = ctx.context_configs[key].system_instruction
    policy = (message.system_instruction or "").strip()
    if not policy:
        return base
    return f"{base}\n{policy}"


async def complete_task(request_id: str, key: str, message: CompleteRequest):
    waiting_requests[request_id].status = Status.IN_PROGRESS
    try:
        message_parsed = format_message(message)
        prompt = (
            ctx.contextualize_prompt(key, message_parsed)
            if message.needs_context
            else message_parsed
        )
        model_response = await client.prompt_model(prompt, resolve_system_instruction(key, message))
        logger.info(f"\n{prompt}\n")

        ctx.add_message_to_context(
            key,
            Message(
                message=message.message,
                response=model_response,
                timestamp=datetime.now(),
                metadata=message.metadata,
            ),
        )
    except Exception as e:
        detail = str(e).strip() or type(e).__name__
        waiting_requests[request_id].status = Status.ERROR
        waiting_requests[request_id].error = detail
        logger.exception(
            "Inference failed request_id=%s key=%s error_type=%s detail=%s",
            request_id,
            key,
            type(e).__name__,
            detail,
        )
        return

    waiting_requests[request_id].status = Status.SUCCESS
    waiting_requests[request_id].result = model_response
    logger.info(f"Completed request {request_id} for key {key}. Response: {model_response}")


# Get a completion for the given message
@app.post("/inference/{key}/complete", status_code=APIStatus.HTTP_202_ACCEPTED)
async def complete(key: str, message: CompleteRequest):
    request_id = generate_request_id()
    waiting_requests[request_id] = PollingRequest(
        request_id=request_id,
        status=Status.PENDING,
        result=None,
        error=None,
    )
    asyncio.create_task(
        complete_task(
            request_id,
            key,
            message,
        )
    )
    return {"request_id": request_id}


# Get the status of a request
@app.get("/inference/status/{request_id}")
async def status(request_id: str, response: Response):
    if request_id not in waiting_requests:
        response.status_code = APIStatus.HTTP_404_NOT_FOUND
        return {"error": "Request ID not found."}
    request = waiting_requests[request_id]

    if request.status == Status.PENDING:
        return {"status": "pending"}
    elif request.status == Status.IN_PROGRESS:
        return {"status": "in_progress"}
    elif request.status == Status.SUCCESS:
        result = request.result
        del waiting_requests[request_id]
        return {"status": "success", "result": result}
    elif request.status == Status.ERROR:
        error = request.error
        del waiting_requests[request_id]
        response.status_code = APIStatus.HTTP_500_INTERNAL_SERVER_ERROR
        return {"status": "error", "error": error}
    else:
        # Unreachable
        response.status_code = APIStatus.HTTP_500_INTERNAL_SERVER_ERROR
        return {"error": "Unknown status."}


class KnowledgeAnswerRequest(BaseModel):
    system: str
    prompt: str


# The prompt holds members' messages and the reply is built from them, so
# unlike the inference routes this one logs neither. The knowledge service
# waits for the reply, so there is no polling.
@app.post("/knowledge/answer")
async def knowledge_answer(request: KnowledgeAnswerRequest):
    try:
        answer = await knowledge_client.prompt_model(request.prompt, request.system)
    except Exception as e:
        logger.error("Knowledge answer failed error_type=%s", type(e).__name__)
        return JSONResponse(
            status_code=APIStatus.HTTP_502_BAD_GATEWAY,
            content={"error": "The model did not answer."},
        )
    logger.info("Knowledge answer served model=%s", knowledge_client.model_name)
    return {"answer": answer}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=True)
