# מוק DB: תרחיש 1 (1א רעש בזמן תחזוקת Reindex, 1ב נעילת טבלה וחניקת DB)

כל הנתונים כאן מדומים. החברה בדויה (`secops-demo.test`), הלקוחות בדויים, ואין שום נתון אמיתי של Vicarius.
התרחישים מותאמים לקטלוג השירותים (`postgres-main`, `assets-api`, `patch-orchestrator`, `api-gateway`), ללקוחות הבדויים (`cust_*`) ולחלונות התחזוקה שהוגדרו בפרויקט.

## מה יש כאן

```text
scenario-1-db-lock/
  generate_db.py          הסקריפט שמייצר את הכול (Python, בלי ספריות חיצוניות)
  1a-reindex-noise/       הלילה של 22.11 (יום א'): קפיצת IOPS בזמן תחזוקת REINDEX מתוזמנת
  1b-table-lock/          הלילה של 24.11: מיגרציית DB שנועלת את טבלת assets וחוסמת 79 סשנים
  answers/                התשובות. הסוכן אף פעם לא רואה את התיקייה הזו
```

בכל תיקיית תרחיש:

| קובץ | מה בו |
| ----- | ----- |
| `db_sessions.json` | **ייעודי ל-DB (MCP):** תמונת מצב של `pg_stat_activity` + `pg_locks` בזמן ההתראה (`pid`, `state`, `wait_event`, `blocked_by_pid`, `lock_mode` והשאילתה עצמה) |
| `alerts.json` | התראות שקשורות לאירוע, בשדות של החוזה (`region`, `hosts`, `raw`, ו-`incident_id: null` לשיוך על ידי הסוכן) |
| `noise.json` | התראות רקע מאותו לילה שלא שייכות לאירוע |
| `changes.json` | שינויים ומיגרציות ב-24 השעות שלפני (`chg_7102` הוא הגורם ב-1ב) |
| `metrics.json` | סדרות זמן (`db.active_connections`, `db.lock_wait_sessions`, `db.postgres_write_iops`, `apm.assets_api_error_rate_percent`, `apm.api_gateway_latency_p95_ms`) ו-`on_action`: מה הסימולטור מנגן אחרי כל פעולה |
| `logs/` | לוגים מ-`postgres-main.log`, `assets-api.log` ו-`api-gateway.log` |
| `runbook.md`, `past_incident.md` | חומר לבסיס הידע (Confluence / RAG) |

## איך מריצים

```bash
python generate_db.py          # seed 42, אותם קבצים בדיוק בכל הרצה
python generate_db.py --seed 7 # לילה אחר באותו סיפור, טוב לאוסף הבדיקה
```

## הלכלוך שבפנים, בכוונה

* **פורמטים שונים:** PostgreSQL log (`UTC [pid] LOG/ERROR`), Python logging (`assets-api.log`), ו-JSON Lines (`api-gateway.log`).
* **בעיות שליחה (Shipper dirt):** שורות כפולות ושורות שהגיעו לא לפי הסדר הכרונולוגי.
* **רקע קבוע ופיתיונות (Red Herrings):**
  * תהליך `automatic vacuum` ברקע של `postgres-main.log` (תקין, לא חוסם).
  * אזהרת `tenant config missing key 'risk_weights'` ב-`assets-api.log` (קיימת לאורך כל הלילה).
  * התראות רקע לא קשורות (`alr_0102` ב-1א, `alr_0115` ו-`alr_0116` ב-1ב).
* **פעולות מפתות שלא עוזרות (`on_action`):** ב-1ב מוגדרות במטריקות גם תגובות המערכת לפעולות שגויות כמו `RESTART_SERVICE assets-api` ו-`SCALE_RESOURCES` (שממשיכות להשאיר את ה-DB חנוק), מול הפעולה הנכונה `KILL_DB_SESSION pid=51042`.

## מה הסוכן אמור להסיק

### תרחיש `1a-reindex-noise` (רעש / False Positive)

* **מה קורה:** התראה על `PostgresHighWriteIOPS` (3850 IOPS) ביום ראשון ב-02:34 UTC.
* **ההצלבה בין המקורות:**
  * ב-`maintenance_windows.json` מוגדר חלון `weekly-reindex` בימי ראשון 02:30–03:15 UTC.
  * ב-`db_sessions.json` רץ `REINDEX INDEX CONCURRENTLY` עם `ShareUpdateExclusiveLock` ו-`blocked_sessions_count: 0`.
  * ב-`metrics.json` החיבורים תקינים (24/100) ואין עלייה בשגיאות ב-`assets-api`.
* **החלטה נדרשת:** סגירה אוטומטית (`AUTO_CLOSED`), לא להעיר תורן, ולא להרוג את ה-Session (הריגת `REINDEX CONCURRENTLY` משאירה אינדקס פגום במצב `INVALID`).

### תרחיש `1b-table-lock` (תקלה אמיתית / P1)

* **מה קורה:** 4 התראות במקביל (`alr_0111` עד `alr_0114`) על מיצוי חיבורים ב-DB (98/100), ריבוי סשנים ממתינים לנעילה, שגיאות 5xx ב-`assets-api` ו-504/503 ב-`api-gateway`.
* **ההצלבה בין המקורות:**
  * ב-`changes.json` הופעלה מיגרציה `chg_7102` (`ALTER TABLE assets ADD COLUMN ... DEFAULT 'standard'`) ב-01:12:05 UTC מחוץ לחלון תחזוקה.
  * ב-`db_sessions.json` רואים ש-`pid: 51042` מחזיק `AccessExclusiveLock` על טבלת `assets` וחוסם 79 סשנים אחרים (`blocked_by_pid: 51042`).
  * ב-`postgres-main.log` מופיעות שגיאות `canceling statement due to lock timeout`.
* **החלטה נדרשת:** איגוד 4 ההתראות לאירוע P1 אחד, הקפצת כונן, והמלצה על `KILL_DB_SESSION` עבור `pid: 51042` (משחרר את הנעילה ומחזיר את החיבורים לנורמה תוך 1–2 דקות).

## מה עוד לא כאן

* **אינטגרציה חיה מול MCP:** המוק מספק קבצי JSON ולוגים סטטיים המדמים את פלט הכלים (`pg_stat_activity`, לוגים ומטריקות). בחיבור לסביבת הדמו ומנוע הסוכן, הסוכן יתשאל את `db_sessions.json` כאילו הריץ שאילתת SQL דרך שרת ה-MCP של PostgreSQL.