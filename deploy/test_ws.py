"""
Voice pipeline smoke test.

Synthesizes a spoken sentence with edge-tts, sends it over /ws/voice as audio,
and prints the transcript, reply and audio bytes that come back.

Usage: python deploy/test_ws.py [base_url] ["sentence to speak"]
       python deploy/test_ws.py https://<user>-vak.hf.space
"""

import asyncio
import base64
import json
import sys
import time
import uuid

import edge_tts
import websockets


async def speak(text: str) -> bytes:
    chunks = []
    async for chunk in edge_tts.Communicate(text, voice="en-IN-NeerjaNeural").stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])
    return b"".join(chunks)


async def main(base: str, sentence: str) -> int:
    ws_url = base.replace("https://", "wss://").replace("http://", "ws://").rstrip("/")
    uri = f"{ws_url}/ws/voice?session_id=smoke-{uuid.uuid4().hex[:8]}&uid=smoke_test"
    audio = await speak(sentence)
    print(f"Sending {len(audio)} bytes of speech: {sentence!r}")

    got_transcript = got_reply = False
    audio_bytes = 0
    async with websockets.connect(uri, max_size=20 * 1024 * 1024) as ws:
        init = json.loads(await ws.recv())
        print(f"session_init ok (history={len(init.get('history', []))})")

        t0 = time.perf_counter()
        first_audio = None
        await ws.send(json.dumps({"type": "audio", "data": base64.b64encode(audio).decode()}))
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
            kind = msg.get("type")
            if kind == "audio":
                audio_bytes += len(base64.b64decode(msg["data"]))
                first_audio = first_audio or time.perf_counter() - t0
            elif kind == "transcript":
                role = msg.get("role")
                got_transcript |= role == "user"
                got_reply |= role == "assistant"
                print(f"[{role}] {msg.get('text', '')[:200]}")
            elif kind == "done":
                break
            else:
                print(f"[{kind}] {json.dumps(msg)[:200]}")

    print(f"first audio: {first_audio and round(first_audio, 2)}s, total audio: {audio_bytes} bytes")
    ok = got_transcript and got_reply and audio_bytes > 0
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    sentence = sys.argv[2] if len(sys.argv) > 2 else "Tomorrow at 7 am I will go to the gym for forty five minutes."
    sys.exit(asyncio.run(main(base, sentence)))
