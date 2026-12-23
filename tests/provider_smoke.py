import os
import httpx
from dotenv import load_dotenv

load_dotenv()

providers = {
    "Gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "key": os.getenv("GEMINI_API_KEY"),
        "model": "gemini-3.5-flash-lite",
    },
    "Groq": {
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "key": os.getenv("GROQ_API_KEY"),
        "model": "openai/gpt-oss-20b",
    },
}

for name, provider in providers.items():
    print(f"\nTesting {name}...")

    if not provider["key"]:
        print("FAILED: API key missing")
        continue

    try:
        response = httpx.post(
            provider["url"],
            headers={
                "Authorization": f"Bearer {provider['key']}"
            },
            json={
                "model": provider["model"],
                "messages": [
                    {
                        "role": "user",
                        "content": "Reply with just the word READY",
                    }
                ],
                "max_tokens": 256,
            },
            timeout=60,
        )

        if response.status_code == 200:
            result = response.json()
            print("SUCCESS:", result["choices"][0]["message"]["content"])
        else:
            print("FAILED: HTTP", response.status_code)

    except Exception as error:
        print("FAILED:", type(error).__name__)