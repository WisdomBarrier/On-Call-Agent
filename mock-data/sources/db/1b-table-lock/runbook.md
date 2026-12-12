# Runbook: PostgreSQL Lock & Connection Exhaustion
**שירות:** postgres-main · **צוות:** BACKEND · **עודכן:** 2026-11-10

## תסמינים
- עלייה חדה ב-`db.active_connections` (מעל 85 מתוך 100) או ב-`db.lock_wait_time_ms`.
- שגיאות `canceling statement due to lock timeout` או `QueuePool limit reached` בשירותים צורכים (`assets-api`, `patch-orchestrator`).
- קפיצה ב-5xx ב-`api-gateway` על נתיבי `/api/v2/assets` ו-`/api/v2/patches`.

## מה בודקים, לפי הסדר
1. **חלון תחזוקה מתוזמן:** האם רצה כרגע עבודה מתוזמנת ב-`maintenance_windows.json` (כגון `nightly-backup` או `weekly-reindex` בימי ראשון ב-02:30 UTC)?
2. **סשנים חוסמים (`db_sessions.json` / `pg_stat_activity`):** בודקים האם קיים PID במצב `active` שמחזיק `AccessExclusiveLock` או `ShareLock` ומופיע בשדה `blocked_by_pid` של שאילתות אחרות.
3. **שינויים אחרונים (`changes.json`):** האם עלה Deploy או הורצה מיגרציה / סקריפט תחזוקה ידני בדקות שלפני הנעילה?
4. **הפרדה מרעש רקע:** תהליכי `autovacuum` רגילים או שאילתות אנליטיקה איטיות בודדות שאינן חוסמות סשנים אחרים אינם סיבה להרוג סשן.

## Hotfix
- אם מזוהה PID בודד שחוסם שרשרת של סשנים (`blocked_sessions_count >= 5`) ואינו חלק מחלון תחזוקה מתוזמן: מריצים `KILL_DB_SESSION` עבור אותו `pid` בלבד.
- שחרור הנעילה אמור לרוקן את תור החיבורים תוך 1–2 דקות.

## מתי לא לעשות כלום
- במהלך `weekly-reindex` (ימי ראשון 02:30–03:15 UTC) אם `REINDEX CONCURRENTLY` רץ, שיעור השגיאות נמוך מ-1%, ואין סשנים חסומים (`blocked_by_pid` ריק).

## מה לא עוזר
- `RESTART_SERVICE` ל-`assets-api` או `patch-orchestrator`: ה-Pods יעלו מחדש ומיד ייתקעו שוב על אותה נעילה ב-DB.
- `SCALE_RESOURCES` ל-`assets-api`: הוספת Pods רק מגדילה את כמות החיבורים שמנסים להיכנס ל-DB הנעול ומחמירה את מיצוי ה-Pool.
