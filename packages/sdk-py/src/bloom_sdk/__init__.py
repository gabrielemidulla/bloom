"""bloom-sdk: build Bloom modules.

import bloom_sdk

app = bloom_sdk.Module()

@app.get("/hello")
async def hello(user: bloom_sdk.User) -> dict[str, str]:
    return {"message": f"Hello, {user.name}!"}
"""

from bloom_sdk import agent
from bloom_sdk import items
from bloom_sdk.app import Module
from bloom_sdk.app import ProblemError
from bloom_sdk.core import BloomError
from bloom_sdk.users import User
from bloom_sdk.users import UserInfo

__all__ = [
    "BloomError",
    "Module",
    "ProblemError",
    "User",
    "UserInfo",
    "agent",
    "items",
]
