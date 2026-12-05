"""Hello: greets the signed-in user and writes them a short poem."""

from typing import Annotated

import bloom_sdk
import pydantic


class Settings(pydantic.BaseModel):
    """What an admin can change in the dashboard."""

    greeting: str = pydantic.Field(
        "Hello", description="Said before the user's name."
    )


app = bloom_sdk.Module(settings=Settings, title="Hello")


class Greeting(pydantic.BaseModel):
    """A greeting for the signed-in user."""

    message: str


class PoemRequest(pydantic.BaseModel):
    """What to write about."""

    topic: Annotated[
        str, pydantic.StringConstraints(min_length=1, max_length=200)
    ]


class Poem(pydantic.BaseModel):
    """A short poem."""

    text: str


@app.get("/hello")
async def get_greeting(user: bloom_sdk.User) -> Greeting:
    """Greets the user with the configured greeting."""
    settings = await app.settings()
    return Greeting(message=f"{settings.greeting}, {user.name}!")


@app.post("/poem")
async def write_poem(body: PoemRequest, user: bloom_sdk.User) -> Poem:
    """Writes a four-line poem about a topic, for the user."""
    text = await app.models.chat(
        "writer",
        [
            {
                "role": "system",
                "content": "Write a cheerful four-line poem. Reply with the "
                "poem only.",
            },
            {
                "role": "user",
                "content": f"A poem for {user.name} about {body.topic}.",
            },
        ],
        # Thinking models would spend their answer reasoning about a poem.
        chat_template_kwargs={"enable_thinking": False},
    )
    return Poem(text=text.strip())
