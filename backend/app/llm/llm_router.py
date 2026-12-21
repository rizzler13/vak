"""
vāk — LLM Client Router

Dynamically routes LLM completions, structured insights, and cognitive focus reports
across Cerebras, OpenRouter, and Groq with transparent fallback handling.
"""

import json
import re
import logging
import time
from collections.abc import AsyncGenerator

from app.config import settings
from app.llm.groq_client import GroqClient

logger = logging.getLogger("vak.llm_router")


# provider:model -> unix time before which it is skipped (rate limited / unpaid)
_cooldown_until: dict[str, float] = {}


def _note_failure(name: str, res) -> None:
    """Skip a model for a while after 429 (rate limit) or 401/402 (bad key / no credit)."""
    if res.status_code == 429:
        wait = res.headers.get("retry-after")
        m = re.search(r"try again in ([\d.]+)(m?s)", res.text)
        seconds = float(wait) if wait and wait.replace(".", "").isdigit() else (
            float(m.group(1)) / (1000 if m.group(2) == "ms" else 1) if m else 60
        )
        _cooldown_until[name] = time.time() + min(seconds, 3600)
    elif res.status_code in (401, 402, 403):
        _cooldown_until[name] = time.time() + 3600


class LLMRouter:
    """
    Unified router that handles LLM completions, structured updates, and focus analytics.
    Attempts Cerebras/OpenRouter based on configuration and falls back to Groq.
    """

    def __init__(self):
        self._groq = None
        if settings.groq_api_key:
            try:
                self._groq = GroqClient()
            except Exception as e:
                logger.warning(f"Failed to initialize Groq client: {e}")

    async def _stream_httpx(self, url: str, headers: dict, body: dict) -> AsyncGenerator[str, None]:
        """Utility to stream OpenAI-compatible API endpoints using httpx."""
        import httpx
        async with httpx.AsyncClient(timeout=10.0) as client:
            async with client.stream("POST", url, headers=headers, json=body) as response:
                if response.status_code != 200:
                    error_text = await response.aread()
                    raise RuntimeError(f"HTTP {response.status_code}: {error_text.decode('utf-8')}")

                byte_buffer = bytearray()
                async for chunk in response.aiter_bytes():
                    byte_buffer.extend(chunk)
                    while b"\n" in byte_buffer:
                        line_bytes, byte_buffer = byte_buffer.split(b"\n", 1)
                        line = line_bytes.decode("utf-8", errors="ignore").strip()
                        if line.startswith("data:"):
                            data_content = line[5:].strip()
                            if data_content == "[DONE]":
                                break
                            try:
                                json_data = json.loads(data_content)
                                delta = json_data["choices"][0]["delta"]
                                if "content" in delta and delta["content"]:
                                    yield delta["content"]
                            except Exception:
                                pass

    async def stream_response(self, messages: list[dict]) -> AsyncGenerator[str, None]:
        """
        Stream response tokens. Routes through:
        1. Groq (qwen/qwen3.8-27b - ultra-low voice latency ~150ms)
        2. Cerebras (fallback)
        3. OpenRouter (fallback)
        """
        # 1. Groq
        if self._groq:
            try:
                logger.info("Routing completion request to Groq...")
                async for token in self._groq.stream_response(messages):
                    yield token
                return
            except Exception as e:
                logger.warning(f"Groq call failed: {e}. Falling back...")

        # 2. Cerebras
        if settings.cerebras_api_key:
            try:
                logger.info("Routing completion request to Cerebras...")
                url = "https://api.cerebras.ai/v1/chat/completions"
                headers = {
                    "Authorization": f"Bearer {settings.cerebras_api_key}",
                    "Content-Type": "application/json"
                }
                body = {
                    "model": settings.cerebras_model,
                    "messages": messages,
                    "stream": True,
                    "temperature": 0.7,
                    "max_tokens": 1024
                }
                t_start = time.perf_counter()
                first = True
                async for token in self._stream_httpx(url, headers, body):
                    if first:
                        logger.info(f"Cerebras first token: {(time.perf_counter() - t_start)*1000:.0f}ms")
                        first = False
                    yield token
                return
            except Exception as e:
                logger.warning(f"Cerebras call failed: {e}. Falling back...")

        # 3. OpenRouter
        if settings.openrouter_api_key:
            try:
                logger.info("Routing completion request to OpenRouter...")
                url = "https://openrouter.ai/api/v1/chat/completions"
                headers = {
                    "Authorization": f"Bearer {settings.openrouter_api_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://triplespeed.com",
                    "X-Title": "vak"
                }
                body = {
                    "model": settings.openrouter_model,
                    "messages": messages,
                    "stream": True,
                    "temperature": 0.7,
                    "max_tokens": 1024
                }
                t_start = time.perf_counter()
                first = True
                async for token in self._stream_httpx(url, headers, body):
                    if first:
                        logger.info(f"OpenRouter first token: {(time.perf_counter() - t_start)*1000:.0f}ms")
                        first = False
                    yield token
                return
            except Exception as e:
                logger.warning(f"OpenRouter call failed: {e}. Falling back...")

        raise RuntimeError("No LLM client available to handle completions.")

    async def complete_with_tools(self, messages: list[dict], tools: list[dict]) -> dict:
        """
        One non-streaming turn with tool calling. Returns
        {"content": str, "tool_calls": [{"id", "name", "arguments"}]}.
        Tries Groq (main, then fallback model), Cerebras, OpenRouter.
        """
        import httpx

        def parse(message: dict) -> dict:
            content = re.sub(r"(?s)<think>.*?</think>", "", message.get("content") or "").strip()
            calls = [
                {"id": c["id"], "name": c["function"]["name"], "arguments": c["function"].get("arguments") or "{}"}
                for c in (message.get("tool_calls") or [])
            ]
            return {"content": content, "tool_calls": calls}

        attempts = []
        if settings.groq_api_key:
            # Each Groq model has its own free quota; gpt-oss handles tool calls most reliably
            for model in dict.fromkeys(settings.groq_tool_models.split(",") + [settings.groq_model]):
                attempts.append(("groq", "https://api.groq.com/openai/v1/chat/completions",
                                 settings.groq_api_key, model.strip()))
        if settings.gemini_api_key:
            attempts.append(("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                             settings.gemini_api_key, settings.gemini_model))
        if settings.cerebras_api_key:
            attempts.append(("cerebras", "https://api.cerebras.ai/v1/chat/completions",
                             settings.cerebras_api_key, settings.cerebras_model))
        if settings.openrouter_api_key:
            attempts.append(("openrouter", "https://openrouter.ai/api/v1/chat/completions",
                             settings.openrouter_api_key, settings.openrouter_model))

        for provider, url, key, model in attempts:
            name = f"{provider}:{model}"
            if _cooldown_until.get(name, 0) > time.time():
                continue
            body = {"model": model, "messages": messages, "temperature": 0.3, "max_tokens": 1024}
            if tools:
                body["tools"] = tools
                body["tool_choice"] = "auto"
            try:
                t_start = time.perf_counter()
                async with httpx.AsyncClient(timeout=30.0) as client:
                    res = await client.post(url, headers={"Authorization": f"Bearer {key}"}, json=body)
                if res.status_code != 200:
                    _note_failure(name, res)
                    raise RuntimeError(f"HTTP {res.status_code}: {res.text[:300]}")
                result = parse(res.json()["choices"][0]["message"])
                logger.info(f"{name} tool turn: {(time.perf_counter() - t_start) * 1000:.0f}ms, "
                            f"{len(result['tool_calls'])} tool call(s)")
                return result
            except Exception as e:
                logger.warning(f"{name} tool turn failed: {e}. Falling back...")

        raise RuntimeError("No LLM client available for tool calls.")

    async def stream_sentences(self, messages: list[dict]) -> AsyncGenerator[str, None]:
        """Stream complete sentences for voice loop pipelines."""
        buffer = ""
        sentence_endings = {".", "?", "!", ";"}

        async for token in self.stream_response(messages):
            buffer += token
            while buffer:
                best_pos = -1
                for ending in sentence_endings:
                    pos = buffer.find(ending)
                    if pos != -1:
                        after_pos = pos + 1
                        if after_pos >= len(buffer) or buffer[after_pos] in (" ", '"', "'", "\n"):
                            if best_pos == -1 or pos < best_pos:
                                best_pos = pos

                if best_pos != -1:
                    sentence = buffer[: best_pos + 1].strip()
                    buffer = buffer[best_pos + 1 :].lstrip()
                    if sentence:
                        yield sentence
                else:
                    break

        if buffer.strip():
            yield buffer.strip()

    async def generate_insights(self, history: list[dict], current_insights: dict) -> dict:
        """Update user profile insights in the background. Uses OpenRouter -> Cerebras -> Groq."""
        formatted_history = "\n".join(
            [f"{m['role'].upper()}: {m['content']}" for m in history if m['role'] in ("user", "assistant")]
        )
        synthesis_prompt = f"""You are the backend cognitive synthesizer for vāk, an emotionally intelligent thinking partner.
Your job is to read the latest conversation exchanges and the user's existing profile context, and generate an updated, distilled JSON profile.

Existing profile context:
{json.dumps(current_insights, indent=2)}

Latest conversation history:
{formatted_history}

Analyze the user's statements, emotions, struggles, avoidances, triggers, and the people they mention. Update the profile to reflect these.
Keep the profile extremely high quality, clear, and actionable. Do not add fluff.

Return ONLY a valid JSON object matching this schema:
{{
  "recurring_avoidances": ["list of specific tasks, emotions, or topics the user actively avoids or deflects"],
  "emotional_triggers": ["specific situations, thoughts, or feelings that cause anxiety, stagnation, or defense mechanisms"],
  "philosophy_alignment": "A single sentence explaining what type of energy they need right now (e.g. David Goggins radical accountability, Stoic presence, or Taoist stillness)",
  "key_people": {{
    "name": "brief description of relation and context"
  }}
}}

Respond with the JSON block and nothing else. Do not wrap in markdown code blocks.
"""
        messages = [{"role": "user", "content": synthesis_prompt}]

        # 1. Groq (Primary & fast)
        if self._groq:
            try:
                logger.info("Routing insights generation to Groq...")
                return await self._groq.generate_insights(history, current_insights)
            except Exception as e:
                logger.warning(f"Groq insights call failed: {e}. Falling back...")

        # 2. OpenRouter (Fallback)
        if settings.openrouter_api_key:
            try:
                logger.info("Routing insights generation to OpenRouter...")
                import httpx
                headers = {
                    "Authorization": f"Bearer {settings.openrouter_api_key}",
                    "Content-Type": "application/json",
                    "X-Title": "vak"
                }
                body = {
                    "model": settings.openrouter_model,
                    "messages": messages,
                    "temperature": 0.2,
                    "max_tokens": 512
                }
                async with httpx.AsyncClient(timeout=15.0) as client:
                    response = await client.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=body)
                    if response.status_code == 200:
                        content = response.json()["choices"][0]["message"]["content"].strip()
                        return self._clean_json(content)
            except Exception as e:
                logger.warning(f"OpenRouter insights call failed: {e}. Falling back...")

        # 3. Cerebras (Fallback)
        if settings.cerebras_api_key:
            try:
                logger.info("Routing insights generation to Cerebras...")
                import httpx
                headers = {
                    "Authorization": f"Bearer {settings.cerebras_api_key}",
                    "Content-Type": "application/json"
                }
                body = {
                    "model": settings.cerebras_model,
                    "messages": messages,
                    "temperature": 0.2,
                    "max_tokens": 512
                }
                async with httpx.AsyncClient(timeout=10.0) as client:
                    response = await client.post("https://api.cerebras.ai/v1/chat/completions", headers=headers, json=body)
                    if response.status_code == 200:
                        content = response.json()["choices"][0]["message"]["content"].strip()
                        return self._clean_json(content)
            except Exception as e:
                logger.warning(f"Cerebras insights call failed: {e}. Falling back...")

        return current_insights

    async def generate_session_title(self, history: list[dict]) -> str:
        """
        Generates a cool, punchy, 2-3 word title for the session based on the conversation topic.
        Uses OpenRouter -> Cerebras -> Groq for fallback.
        """
        user_msgs = [m['content'] for m in history if m['role'] == 'user']
        if not user_msgs:
            return "Seeking Clarity"
            
        context = "\n".join(user_msgs[:3])
        prompt = f"""You are the backend focus analyst for vāk.
Review the following user thoughts and generate a cool, punchy, non-corporate, and non-clinical title (maximum 3 words) summarizing the core struggle or theme.
Do NOT use clinical jargon or generic names. Use the tone of a perceptive friend.

Examples:
- User talking about code architecture vs CSS -> "Logic vs Styling"
- User talking about starting a new project -> "Project Launch Clarity"
- User anxious about a deadline -> "Deadline Friction"
- User struggling with work focus -> "Focus Stagnation"

User thoughts:
{context}

Respond ONLY with the 2-3 word title. No quotes, no prefix, no markdown.
"""
        messages = [{"role": "user", "content": prompt}]

        # 1. Groq (Primary & fast)
        if self._groq:
            try:
                logger.info("Routing title generation to Groq...")
                response = await self._groq._client.chat.completions.create(
                    model=self._groq._model,
                    messages=messages,
                    temperature=0.2,
                    max_tokens=16
                )
                content = response.choices[0].message.content.strip()
                return content.replace('"', '').replace("'", "")
            except Exception as e:
                logger.warning(f"Groq title call failed: {e}. Falling back...")

        # 2. OpenRouter (Fallback)
        if settings.openrouter_api_key:
            try:
                logger.info("Routing title generation to OpenRouter...")
                import httpx
                headers = {
                    "Authorization": f"Bearer {settings.openrouter_api_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://triplespeed.com",
                    "X-Title": "vak"
                }
                body = {
                    "model": settings.openrouter_model,
                    "messages": messages,
                    "temperature": 0.2,
                    "max_tokens": 16
                }
                async with httpx.AsyncClient(timeout=10.0) as client:
                    response = await client.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=body)
                    if response.status_code == 200:
                        content = response.json()["choices"][0]["message"]["content"].strip()
                        return content.replace('"', '').replace("'", "")
            except Exception as e:
                logger.warning(f"OpenRouter title call failed: {e}. Falling back...")

        # 3. Cerebras (Fallback)
        if settings.cerebras_api_key:
            try:
                logger.info("Routing title generation to Cerebras...")
                import httpx
                headers = {
                    "Authorization": f"Bearer {settings.cerebras_api_key}",
                    "Content-Type": "application/json"
                }
                body = {
                    "model": settings.cerebras_model,
                    "messages": messages,
                    "temperature": 0.2,
                    "max_tokens": 16
                }
                async with httpx.AsyncClient(timeout=10.0) as client:
                    response = await client.post("https://api.cerebras.ai/v1/chat/completions", headers=headers, json=body)
                    if response.status_code == 200:
                        content = response.json()["choices"][0]["message"]["content"].strip()
                        return content.replace('"', '').replace("'", "")
            except Exception as e:
                logger.warning(f"Cerebras title call failed: {e}. Falling back...")

        # Static fallback of coolnames
        from datetime import datetime
        hour = datetime.now().hour
        if 5 <= hour < 12:
            return "Morning Alignment"
        elif 12 <= hour < 17:
            return "Midday Focus"
        elif 17 <= hour < 22:
            return "Evening Review"
        else:
            return "Night Drift"

    async def generate_session_report(self, history: list[dict]) -> dict:
        """
        Synthesizes an honest commitment ledger and say-do report for the session.
        Replaces unvalidated psychological scores with factual commitment metrics (§14).
        """
        formatted_history = "\n".join(
            [f"{m['role'].upper()}: {m['content']}" for m in history if m['role'] in ("user", "assistant")]
        )
        report_prompt = f"""You are the backend commitment analyst for vāk.
Review this conversation transcript and extract factual commitment execution metrics.
Do NOT fabricate psychological scores (e.g. attentional entropy, narrative coherence, emotional granularity).
Focus strictly on:
1. Commitments made by the user vs intentions vs past actions.
2. The single highest priority commitment ("minimum win").
3. Stated or implied blockers (e.g. too_big, overplanned, forgot, low_energy, external_event).
4. Realistic capacity sizing and next tiny starting step.

Latest conversation history:
{formatted_history}

Return ONLY a valid JSON object matching this schema:
{{
  "say_do_rate": "Calibrating (0 / 0)",
  "commitments_summary": {{
    "proposed": 0,
    "confirmed": 0,
    "completed": 0,
    "missed": 0
  }},
  "minimum_win": "The single task that makes the day count, or 'None specified'",
  "blockers_identified": ["list of concrete blockers mentioned by user or empty"],
  "capacity_status": {{
    "estimated_minutes": 0,
    "capacity_limit_minutes": 180,
    "realistic": true
  }},
  "execution_patterns": {{
    "peak_window": "Mornings or evening based on transcript or 'Calibrating'",
    "planning_multiplier": "1.5x (baseline default)",
    "top_blocker": "None detected or specific blocker"
  }},
  "actionable_insights": [
    "Concrete, non-judgmental observation based strictly on what the user said they would do.",
    "Tiny <=2 minute next step to start the highest-priority commitment."
  ]
}}

Respond with the JSON block and nothing else. Do not wrap in markdown code blocks.
"""
        messages = [{"role": "user", "content": report_prompt}]
        default_report = {
            "say_do_rate": "Calibrating (0 / 0)",
            "commitments_summary": {
                "proposed": 0,
                "confirmed": 0,
                "completed": 0,
                "missed": 0
            },
            "minimum_win": "None specified",
            "blockers_identified": [],
            "capacity_status": {
                "estimated_minutes": 0,
                "capacity_limit_minutes": 180,
                "realistic": True
            },
            "execution_patterns": {
                "peak_window": "Calibrating (requires 3+ sessions)",
                "planning_multiplier": "1.5x (baseline default)",
                "top_blocker": "None detected yet"
            },
            "actionable_insights": [
                "No commitments logged yet. Start a session in the terminal and speak or type what you plan to do today."
            ]
        }

        # 1. Groq (Primary & fast)
        if self._groq:
            try:
                logger.info("Routing report generation to Groq...")
                response = await self._groq._client.chat.completions.create(
                    model=self._groq._model,
                    messages=messages,
                    temperature=0.2,
                    max_tokens=1024
                )
                content = response.choices[0].message.content.strip()
                return self._clean_json(content)
            except Exception as e:
                logger.warning(f"Groq report generation failed: {e}. Falling back...")

        # 2. OpenRouter (Fallback)
        if settings.openrouter_api_key:
            try:
                logger.info("Routing report generation to OpenRouter...")
                import httpx
                headers = {
                    "Authorization": f"Bearer {settings.openrouter_api_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://triplespeed.com",
                    "X-Title": "vak"
                }
                body = {
                    "model": settings.openrouter_model,
                    "messages": messages,
                    "temperature": 0.2,
                    "max_tokens": 1024
                }
                async with httpx.AsyncClient(timeout=20.0) as client:
                    response = await client.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=body)
                    if response.status_code == 200:
                        content = response.json()["choices"][0]["message"]["content"].strip()
                        return self._clean_json(content)
            except Exception as e:
                logger.warning(f"OpenRouter report generation failed: {e}. Falling back...")

        # 3. Cerebras (Fallback)
        if settings.cerebras_api_key:
            try:
                logger.info("Routing report generation to Cerebras...")
                import httpx
                headers = {
                    "Authorization": f"Bearer {settings.cerebras_api_key}",
                    "Content-Type": "application/json"
                }
                body = {
                    "model": settings.cerebras_model,
                    "messages": messages,
                    "temperature": 0.2,
                    "max_tokens": 1024
                }
                async with httpx.AsyncClient(timeout=15.0) as client:
                    response = await client.post("https://api.cerebras.ai/v1/chat/completions", headers=headers, json=body)
                    if response.status_code == 200:
                        content = response.json()["choices"][0]["message"]["content"].strip()
                        return self._clean_json(content)
            except Exception as e:
                logger.warning(f"Cerebras report generation failed: {e}. Falling back...")

        return default_report

    def _clean_json(self, content: str) -> dict:
        """Strip markdown ticks and load JSON."""
        cleaned = content.strip()
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines[-1].startswith("```"):
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()
        return json.loads(cleaned)
