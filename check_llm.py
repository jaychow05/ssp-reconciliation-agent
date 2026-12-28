
import os
import time

from dotenv import load_dotenv
from ollama import Client

load_dotenv()

MODEL = os.getenv("LLM_MODEL", "qwen2.5:3b")

HOST = os.getenv(
    "OLLAMA_HOST",
    "http://localhost:11434"
)

client = Client(
    host=HOST,
    timeout=180.0
)

print("Testing local LLM connection...")
print(f"Model: {MODEL}")

start_time = time.perf_counter()

response = client.chat(
    model=MODEL,
    messages=[
        {
            "role": "system",
            "content": (
                "You are a programmatic advertising "
                "reconciliation assistant. "
                "IVT stands for Invalid Traffic."
            )
        },
        {
            "role": "user",
            "content": (
                "What does IVT mean in programmatic "
                "advertising, and should an SSP approve "
                "an unverified IVT deduction?"
            )
        }
    ],
    options={
        "temperature": 0,
        "num_ctx": 2048,
        "num_predict": 250
    }
)

elapsed_time = time.perf_counter() - start_time

print("\nMODEL RESPONSE")
print("=" * 50)
print(response.message.content)

print("\nPERFORMANCE")
print("=" * 50)
print(f"Response time: {elapsed_time:.2f} seconds")
print("Local LLM connection successful.")
