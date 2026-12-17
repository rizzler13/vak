"""
vāk — Notion Notes & Execution Sync Provider

Features:
1. Formats daily execution plans, structured commitments, and shift insights into rich Notion pages.
2. Supports live Notion API v1 integration (via NOTION_API_KEY + NOTION_DATABASE_ID or NOTION_PAGE_ID).
3. Resilient local markdown cache: When Notion API token is not yet configured, automatically formats
   and persists structured Notion markdown notes to disk (data/notion_notes/) so no thought or commitment is ever lost.
4. Auto-sync triggerable from voice, terminal, or background plan generation.
"""

import os
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any

import httpx

from app.config import settings

logger = logging.getLogger("vak.notion")

# Directory for offline / local Notion-formatted note backups
_NOTION_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "notion_notes"
_NOTION_DIR.mkdir(parents=True, exist_ok=True)


class NotionProvider:
    """
    Manages structured export and synchronization of Vāk session insights,
    daily commitments, and execution summaries to Notion.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        database_id: Optional[str] = None,
        page_id: Optional[str] = None,
    ):
        self.api_key = api_key or settings.notion_api_key
        self.database_id = database_id or settings.notion_database_id
        self.page_id = page_id or settings.notion_page_id

    @property
    def is_configured(self) -> bool:
        """Returns True if live Notion credentials are provided."""
        return bool(self.api_key and (self.database_id or self.page_id))

    def format_session_markdown(
        self,
        session_id: str,
        title: str,
        history: List[Dict[str, Any]],
        commitments: List[Dict[str, Any]],
        insights: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Formats session deliverables into a rich, human-readable Notion-compatible Markdown document.
        """
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        page_title = title or f"Vāk Execution Shift — {session_id[:8]}"

        lines = [
            f"# 🎯 {page_title}",
            f"> **Captured by Vāk** | {now_str} | Session ID: `{session_id}`",
            "",
            "## 📋 Scheduled Action Blocks & Commitments",
        ]

        if commitments:
            for c in commitments:
                text = c.get("text_en") or c.get("text") or "Commitment"
                due = c.get("due_at") or ""
                time_display = ""
                if due:
                    try:
                        time_display = f"**{due.split('T')[-1][:5]}** | "
                    except Exception:
                        pass
                effort = f" ({c.get('effort_est_min')} min)" if c.get("effort_est_min") else ""
                cat = f" `[{c.get('category', 'task').upper()}]`" if c.get("category") else ""
                status = "[x]" if c.get("state") == "DONE" else "[ ]"
                lines.append(f"- {status} {time_display}{text}{effort}{cat}")
        else:
            lines.append("- [ ] No specific time-blocked commitments registered.")

        lines.extend([
            "",
            "## ⚡ Behavioral Insights & Focus Profile",
        ])

        if insights:
            avoidances = insights.get("recurring_avoidances", [])
            if avoidances:
                lines.append(f"- **Cognitive Friction / Avoidances**: {', '.join(avoidances)}")
            triggers = insights.get("emotional_triggers", [])
            if triggers:
                lines.append(f"- **Core Behavioral Triggers**: {', '.join(triggers)}")
            focus = insights.get("operational_focus") or insights.get("philosophy_alignment")
            if focus:
                lines.append(f"- **Operational Focus**: {focus}")
        else:
            lines.append("- Profile calibrating. No historical drift patterns recorded.")

        lines.extend([
            "",
            "## 💬 Key Dialogue & Execution Takeaways",
        ])

        user_exchanges = [m for m in history if m.get("role") in ("user", "assistant")]
        if user_exchanges:
            for msg in user_exchanges[-6:]:
                role = "👤 USER" if msg.get("role") == "user" else "⚡ VĀK"
                content = (msg.get("content") or "").replace("\n", " ").strip()
                if content:
                    lines.append(f"- **{role}**: {content}")
        else:
            lines.append("- Direct planning session completed.")

        return "\n".join(lines) + "\n"

    def _build_notion_blocks(
        self,
        title: str,
        commitments: List[Dict[str, Any]],
        insights: Optional[Dict[str, Any]],
        history: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Constructs Notion API Block Objects."""
        blocks = []

        # Callout block: Focus Summary
        blocks.append({
            "object": "block",
            "type": "callout",
            "callout": {
                "rich_text": [{
                    "type": "text",
                    "text": {"content": f"Vāk Strategy & Execution Plan — {datetime.now().strftime('%Y-%m-%d')}"}
                }],
                "icon": {"emoji": "⚡"}
            }
        })

        # Heading 2: Action Blocks
        blocks.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {
                "rich_text": [{"type": "text", "text": {"content": "Scheduled Action Blocks & Commitments"}}]
            }
        })

        if commitments:
            for c in commitments:
                text = c.get("text_en") or c.get("text") or "Commitment"
                due = c.get("due_at") or ""
                time_label = f"[{due.split('T')[-1][:5]}] " if due else ""
                cat_label = f" ({c.get('category', 'task')})" if c.get("category") else ""
                blocks.append({
                    "object": "block",
                    "type": "to_do",
                    "to_do": {
                        "rich_text": [{"type": "text", "text": {"content": f"{time_label}{text}{cat_label}"}}],
                        "checked": c.get("state") == "DONE"
                    }
                })
        else:
            blocks.append({
                "object": "block",
                "type": "paragraph",
                "paragraph": {
                    "rich_text": [{"type": "text", "text": {"content": "No scheduled blocks."}}]
                }
            })

        # Heading 2: Insights
        if insights:
            blocks.append({
                "object": "block",
                "type": "heading_2",
                "heading_2": {
                    "rich_text": [{"type": "text", "text": {"content": "Behavioral Insights"}}]
                }
            })
            for k in ("recurring_avoidances", "emotional_triggers", "operational_focus"):
                val = insights.get(k)
                if val:
                    content_str = f"{k.replace('_', ' ').capitalize()}: {', '.join(val) if isinstance(val, list) else val}"
                    blocks.append({
                        "object": "block",
                        "type": "bulleted_list_item",
                        "bulleted_list_item": {
                            "rich_text": [{"type": "text", "text": {"content": content_str}}]
                        }
                    })

        return blocks

    async def sync_session_notes(
        self,
        session_id: str,
        title: str,
        history: List[Dict[str, Any]],
        commitments: List[Dict[str, Any]],
        insights: Optional[Dict[str, Any]] = None,
        user_id: str = "default",
    ) -> Dict[str, Any]:
        """
        Syncs session notes to Notion API if configured, and always persists
        the local Markdown export in data/notion_notes/.
        """
        markdown_content = self.format_session_markdown(session_id, title, history, commitments, insights)

        # 1. Always write local fallback markdown
        safe_title = "".join(c for c in (title or "session") if c.isalnum() or c in ("-", "_")).strip()
        date_stamp = datetime.now().strftime("%Y%m%d")
        filename = f"{user_id}_{date_stamp}_{session_id[:8]}_{safe_title}.md"
        local_path = _NOTION_DIR / filename
        try:
            local_path.write_text(markdown_content, encoding="utf-8")
            logger.info(f"Saved local Notion markdown backup to: {local_path}")
        except Exception as e:
            logger.warning(f"Could not write local Notion note file: {e}")

        # 2. If Notion API configured, push to remote workspace
        if self.is_configured:
            try:
                headers = {
                    "Authorization": f"Bearer {self.api_key}",
                    "Notion-Version": "2022-06-28",
                    "Content-Type": "application/json",
                }

                page_title = title or f"Vāk Execution Shift — {datetime.now().strftime('%b %d')}"
                blocks = self._build_notion_blocks(page_title, commitments, insights, history)

                payload: Dict[str, Any] = {
                    "children": blocks[:100],  # Notion max 100 children per create request
                }

                if self.database_id:
                    payload["parent"] = {"database_id": self.database_id}
                    payload["properties"] = {
                        "Name": {
                            "title": [{"text": {"content": page_title}}]
                        }
                    }
                elif self.page_id:
                    payload["parent"] = {"page_id": self.page_id}
                    payload["properties"] = {
                        "title": [{"text": {"content": page_title}}]
                    }

                async with httpx.AsyncClient(timeout=15.0) as client:
                    res = await client.post("https://api.notion.com/v1/pages", headers=headers, json=payload)
                    if res.status_code in (200, 201):
                        resp_data = res.json()
                        notion_url = resp_data.get("url", "")
                        page_id = resp_data.get("id", "")
                        logger.info(f"Successfully created Notion page: {page_id} ({notion_url})")
                        return {
                            "ok": True,
                            "synced": True,
                            "mode": "notion_api",
                            "page_id": page_id,
                            "url": notion_url,
                            "local_file": str(local_path),
                            "markdown": markdown_content,
                        }
                    else:
                        logger.warning(f"Notion API error: {res.status_code} - {res.text}")
            except Exception as e:
                logger.error(f"Failed to post page to Notion API: {e}", exc_info=True)

        return {
            "ok": True,
            "synced": False,
            "mode": "local_export",
            "message": "Notion API not configured. Note saved to local markdown cache.",
            "local_file": str(local_path),
            "markdown": markdown_content,
        }
