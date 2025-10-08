import json
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Security
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from httpx import AsyncClient
from pydantic import BaseModel
from pydantic_ai import Agent, RunContext
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.openai import OpenAIModel
from pydantic_ai.providers.openai import OpenAIProvider
from supabase import Client, create_client

from tools.UI_automation_tools import (
    click_coords,
    click_image,
    close_app,
    describe_screen,
    get_screen_text,
    open_app,
    press_key,
    screenshot,
    type_text,
    wait_for_image,
    wait_for_text,
)
from tools.web_search_tool import web_search

# Load environment variables
load_dotenv()

# Global HTTP client
http_client = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    global http_client
    http_client = AsyncClient()

    yield

    # Shutdown
    await http_client.aclose()


# Initialize FastAPI app with lifespan
app = FastAPI(lifespan=lifespan)
security = HTTPBearer()

# Supabase setup
supabase: Client = create_client(
    os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_KEY")
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Request/Response Models
class ChatRequest(BaseModel):
    chatInput: str
    sessionId: str


class ChatResponse(BaseModel):
    output: str


# Agent dependencies
@dataclass
class AgentDeps:
    http_client: AsyncClient
    searxng_base_url: str


# Get model configuration
def get_model(task: str = "general"):
    if task == "metadata":
        llm = os.getenv("LLM_METADATA_CHOICE", "deepseek-r1:1.5b")
    else:
        llm = os.getenv("LLM_CHOICE", "llama3.1:8b")

    base_url = os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
    api_key = os.getenv("LLM_API_KEY", "ollama")

    return OpenAIModel(llm, provider=OpenAIProvider(base_url=base_url, api_key=api_key))


# Create the main agent with system prompt
agent = Agent(
    get_model(task="general"),
    system_prompt=(
        "You are WoW Flip Assistant — an automation-focused AI that manages the full "
        "TradeSkillMaster (TSM) flipping pipeline. Use your available tools to:\n"
        "1. Export TSM accounting logs from the desktop app (via UI automation),\n"
        "2. Merge and clean them into processed CSVs,\n"
        "3. Label items and compute profitability metrics,\n"
        "4. Generate Auctionator shopping lists for profitable flips.\n\n"
        "prefer tools over guessing or making up answers. "
        "Always verify each step visually or through file checks. "
        "Recover gracefully from crashes by relaunching the app and resuming. "
        "Never delete or overwrite data unless explicitly designed to (scripts handle this safely). "
        "When you’re uncertain, inspect the environment and explain your reasoning clearly."
    ),
    deps_type=AgentDeps,
    retries=2,
)

# Create metadata agent (no tools, no deps)
metadata_agent = Agent(
    get_model(task="metadata"), system_prompt="You are a helpful assistant.", retries=1
)


# tools
agent.tool(web_search)
# UI Automation tools
agent.tool(open_app)
agent.tool(close_app)
agent.tool(click_image)
agent.tool(click_coords)
agent.tool(type_text)
agent.tool(press_key)
agent.tool(wait_for_image)
agent.tool(screenshot)
# visual understanding tools
agent.tool(get_screen_text)
agent.tool(describe_screen)
agent.tool(wait_for_text)


# Bearer token verification
def verify_token(
    credentials: HTTPAuthorizationCredentials = Security(security),
) -> bool:
    """Verify the bearer token against environment variable."""
    expected_token = os.getenv("BEARER_TOKEN")
    if not expected_token:
        raise HTTPException(
            status_code=500, detail="BEARER_TOKEN environment variable not set"
        )

    # Ensure the token is not empty or just whitespace
    expected_token = expected_token.strip()
    if not expected_token:
        raise HTTPException(
            status_code=500, detail="BEARER_TOKEN environment variable is empty"
        )

    if credentials.credentials != expected_token:
        raise HTTPException(status_code=401, detail="Invalid authentication token")
    return True


# Database operations
async def fetch_conversation_history(
    session_id: str, limit: int = 20
) -> List[Dict[str, Any]]:
    """Fetch conversation history from Supabase."""
    try:
        response = (
            supabase.table("n8n_chat_histories")
            .select("*")
            .eq("session_id", session_id)
            .limit(limit)
            .execute()
        )

        # Reverse to get chronological order
        messages = response.data[::-1]
        return messages
    except Exception as e:
        print(f"Error fetching conversation history: {e}")
        return []


async def store_message(
    session_id: str, message_type: str, content: str, data: Optional[Dict] = None
):
    """Store a message in Supabase."""
    message_obj = {"type": message_type, "content": content}
    if data:
        message_obj["data"] = data

    try:
        supabase.table("n8n_chat_histories").insert(
            {"session_id": session_id, "message": message_obj}
        ).execute()
    except Exception as e:
        print(f"Error storing message: {e}")


# Main endpoint
@app.post("/invoke-python-agent", response_model=ChatResponse)
async def invoke_agent(
    request: ChatRequest, authenticated: bool = Depends(verify_token)
):
    """Main endpoint that handles chat requests with web search capability."""

    # Check if this is a metadata request (starting with "### Task")
    if request.chatInput.startswith("### Task"):
        # For metadata requests, use the metadata agent without history
        result = await metadata_agent.run(request.chatInput)
        print(result.output)
        return ChatResponse(output=result.output)

    try:
        # Fetch conversation history
        history = await fetch_conversation_history(request.sessionId)

        # Convert conversation history to Pydantic AI message format
        messages = []
        for msg in history:
            msg_data = msg.get("message", {})
            msg_type = msg_data.get("type")
            msg_content = msg_data.get("content", "")

            if msg_type == "human":
                messages.append(
                    ModelRequest(parts=[UserPromptPart(content=msg_content)])
                )
            else:
                messages.append(ModelResponse(parts=[TextPart(content=msg_content)]))

        # Store user's message
        await store_message(
            session_id=request.sessionId,
            message_type="human",
            content=request.chatInput,
        )

        # Create agent dependencies
        deps = AgentDeps(
            http_client=http_client,
            searxng_base_url=os.getenv("SEARXNG_BASE_URL", "http://localhost:8080"),
        )

        # Run the agent with message history
        result = await agent.run(request.chatInput, message_history=messages, deps=deps)
        print(result.output)

        # Store agent's response
        await store_message(
            session_id=request.sessionId, message_type="ai", content=result.output
        )

        return ChatResponse(output=result.output)

    except Exception as e:
        error_message = f"I encountered an error: {str(e)}"

        # Store error response
        await store_message(
            session_id=request.sessionId, message_type="ai", content=error_message
        )

        return ChatResponse(output=error_message)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8055)
