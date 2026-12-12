# Runbook: Agent Ingest Errors
**שירות:** agent-ingest · **צוות:** ENDPOINT_AGENT · **עודכן:** 2026-09-02

## תסמינים
- קפיצה ב-4xx או ב-5xx על `POST /api/v2/agents/{id}/report`, לעיתים אצל לקוח אחד בלבד.

## מה בודקים, לפי הסדר
1. **לפי לקוח ולפי גרסת Agent:** האם השגיאות מגיעות רק מגרסה מסוימת (`user_agent`, `agent_version`)?
2. **הפצות Agent (`changes.json`):** האם התחילה הפצה של גרסה חדשה אצל הלקוח בדקות שלפני?
3. **שינויי קונפיגורציה ללקוח:** Rate limit או מכסות. שינוי כזה מתבטא ב-429, לא ב-400.

## Hotfix
- כשגרסת Agent חדשה שולחת סכימה שה-API לא מכיר: מדליקים `api_payload_backward_compat` ללקוח הזה בלבד.

## מה לא עוזר
- Restart ל-`agent-ingest`: הדחייה היא ולידציה של הסכימה, לא תקלה בתהליך.
