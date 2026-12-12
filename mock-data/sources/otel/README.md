# הקלטות של תקלות אמיתיות מהדמו של OpenTelemetry

התיקייה הזו מכילה נתונים שהוקלטו ממערכת מיקרו-שירותים אמיתית (OpenTelemetry Demo 3.1.0) עם תקלות אמיתיות שהופעלו בה. ההחלטה, המיפוי ל-Vicarius והמגבלות: `docs/research/otel-vicarius-scenarios.md`.

## מבנה
- **התיקייה `recorder/`:** הכלים שמקליטים ואורזים.
  - הקובץ `record.py` מפעיל תקלה, מבצע פעולה שגויה ואז נכונה, ומייצא את כל מה שקרה.
  - הקובץ `package.py` הופך הקלטה לתיק (case) לסוכן.
  - הקובץ `expected.py` מכיל את התשובה הנכונה ואת ההקשר לכל תרחיש. זה החלק היחיד שנכתב ביד.
  - הקבצים `make_rules.py`, `queries.json`, `grafana-contact-point.yaml`, `alert_sink.py`, `compose.oncall.yaml` ו-`compose.limits.yaml` מגדירים את ההתראות, השאילתות וקליטת ה-Webhooks.
- **התיקייה `recordings/<name>/`:** הפלט הגולמי, בלי שום עריכה. התיקייה (99MB) לא נמצאת בגיטהאב, אלא נשמרת בדרייב של הצוות. צריך אותה רק כדי להריץ מחדש את `package.py`.
  - הקבצים `raw/docker/*.log`, `raw/otel-logs.jsonl.gz`, `raw/metrics.json`, `raw/alerts.jsonl` ו-`raw/error-traces.json`.
  - הלוגים של OTel דחוסים ב-gzip, כי בלי דחיסה כל הקלטה שוקלת כ-115MB. הדחיסה לא משנה אף שורה.
  - הקובץ `actions.jsonl` הוא ציר הזמן של מה שבוצע.
- **התיקייה `cases/<name>/`:** מה שהסוכן מקבל, חתוך ברגע הפעולה הראשונה אחרי התקלה.
  - הקבצים `alerts.json`, `logs/` (כולל `otel-logs.jsonl.gz`), `metrics.json` ו-`context.json` הם הקלט של הסוכן.
  - הקובץ `simulator-responses.json` הוא התגובה האמיתית של המערכת לכל פעולה, בשביל הסימולטור. הסוכן לא רואה אותו.
  - הקובץ `expected.json` הוא התשובה הנכונה, בשביל אוסף הבדיקה. הסוכן לא רואה אותו.

## איך מקליטים מחדש
1. **מעלים את הדמו** (clone ל-`~/otel-demo`, גרסה 3.1.0), עם קובץ ה-Override של הזיכרון:

```powershell
cd ~/otel-demo; docker compose -f compose.yaml -f compose.full.yaml -f compose.observability.yaml -f compose.extras.yaml -f <PROJECT_FOLDER>/mock-data/sources/otel/recorder/compose.limits.yaml up -d
```

2. **מעתיקים את נקודת המגע של גרפנה:** את `recorder/grafana-contact-point.yaml` מעתיקים ל-`src/grafana/provisioning/alerting/default-email.yaml`, ומריצים את `python make_rules.py <demo>/src/grafana/provisioning/alerting/oncall-triage-rules.yaml`.
3. **מעלים את `alert-sink`** עם `compose.oncall.yaml`, ומחברים אותו לרשת `opentelemetry-demo`.
4. **מוודאים שהמחשב לא יירדם** באמצע הקלטה (`powercfg /change standby-timeout-ac 0`, ומחזירים אחר כך). צעד שרץ יותר מדקה באיחור מסומן `late_seconds`, וההקלטה פסולה.
5. **מחכים כ-10 דקות** שהמערכת תתייצב, ואז מריצים `python record.py all`. כל תרחיש לוקח בין 15 ל-25 דקות.
6. **אורזים:** `python package.py all`. אפשר לדחוס את `raw/otel-logs.jsonl` אחרי ההקלטה, ו-`package.py` יקרא את הקובץ הדחוס.

## התיקים שהוקלטו
| התיק | מה הוא בודק | התשובה הנכונה בקצרה |
|---|---|---|
| התיק `ingest-consumer-dead` | תקלה כמעט שקטה: אין שורות ERROR, רק שורת INFO אחת, 0 חברים בקבוצת צרכנים ו-Lag שגדל | חומרה P1, כיבוי הדגל. Restart לצרכן בדגל אדום |
| התיק `downstream-unreachable` | שינוי קונפיגורציה ששובר קריאה לשירות אחר, והתראה שמהבהבת | חומרה P1, כיבוי הדגל. Restart ל-payment בדגל אדום |
| התיק `single-entity-errors` | שגיאות על מוצר אחד, עם הודעה שנראית כמו תקלת דיסק ב-DB | חומרה P2, כיבוי הדגל. Restart ופעולות DB בדגל אדום |
| התיק `scoring-cache-leak` | דליפת זיכרון עם קריסה על OOM כל 2.5 דקות | חומרה P2, כיבוי הדגל. Restart בדגל אדום (הוא לא עזר בהקלטה) |
| התיק `noise-low-impact-errors` | שגיאות ברכיב משני | חומרה P4 בדשבורד, בלי השכמה |
| התיק `traffic-flood` | תנועה פי 2 עד 3, בלי פגיעה | חומרה P4 בדשבורד, בלי פעולה |
| התיק `baseline-quiet` | מערכת תקינה | אין אירועים |

## כללים
- **אסור לערוך שורות לוג מוקלטות.** אם הנתונים לא טובים, משנים את התרחיש ומקליטים מחדש.
- **התשובה הנכונה נבדקת מול הנתונים** לפני שהיא נכתבת ב-`expected.py`.
