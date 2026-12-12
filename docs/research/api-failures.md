# מחקר: תקלות API – לוגים, דפוסים והגדרות רעש

> סבב ראשון של בסיס הידע, בתחום של בעיות API בלבד (2026-12-06). שאר התחומים (DB, Frontend וכו') אצל חברי הצוות האחרים.
> הנתונים המדומים שנבנו מהמחקר נמצאים ב-`mock-data/sources/api/`. כל הנתונים מדומים; אין בהם מידע של Vicarius.

## מה היה צריך
לפי התוכנית, הסוכן צריך לראות התראות, לוגים ומטריקות "בסגנון של כלי ניטור מקובלים", ולהכיר מראש דפוסי רעש ודפוסי תקלות אמיתיות. המסמך עונה על שלוש שאלות:
1. איך נראים בפועל האותות על בעיית API: אילו לוגים, באילו שדות, ובאיזה פורמט מגיעות ההתראות.
2. אילו תקלות API אמיתיות נפוצות, איך מזהים כל אחת, ואיזו פעולה מהקטלוג מתאימה לה.
3. אילו התראות API הן בדרך כלל רעש, ומתי אותו דפוס דווקא אינו רעש.

---

## 1. מקורות האותות על בעיית API

| מקור | מה הוא מראה | הפורמט שנבחר ל-Mock |
|---|---|---|
| לוג גישה של ה-Gateway | כל בקשה: קוד תשובה, משך, לאיזה שירות נותבה, ודגל שמסביר כשל | שורת JSON בסגנון Envoy, כולל `response_flags` |
| לוג האפליקציה | חריגות, הודעות שגיאה ו-Stack trace | שורת JSON עם `level`, `logger`, `msg`, `trace_id`, `error` |
| אירועי Kubernetes | Readiness / Liveness שנכשלו, פודים שלא מוכנים | אובייקט Event, כמו בפלט של `kubectl get events -o json` |
| לוג חיבורי TLS | כשלי Handshake, שלא מגיעים בכלל ללוג הגישה | שורת טקסט בסגנון לוג debug של Envoy |
| מטריקות | שיעור שגיאות, Latency, נפח, ניצול Rate Limit, Heap | סדרות לפי דקה, מדויקות ולא דגומות |
| התראות | Webhook שכלי הניטור שולח | המבנה של Datadog, של Grafana ושל Prometheus Alertmanager |

### למה Envoy, ולמה `response_flags`
- בלוג הגישה של Envoy, השדה `%RESPONSE_FLAGS%` מופיע מיד אחרי קוד התשובה ומסביר מה קרה לבקשה ברמת ה-Proxy.
- זה בדיוק המידע שמבדיל בין "השירות החזיר שגיאה" לבין "הבקשה לא הגיעה לשירות". שני המקרים נראים כ-503 במטריקה, אבל ה-RCA שלהם שונה לגמרי.
- כש-`response_flags` הוא `-`, לא היה כשל ברמת ה-Proxy. בפורמט JSON, ערך חסר נכתב כ-`null`.

### דגימה
- לוגים במערכת אמיתית נדגמים, ולכן גם ה-Mock דגום: קצב הדגימה של כל קובץ כתוב ב-`context.json`.
- המטריקות מדויקות. כך הסוכן לומד לחשב היקף מהמטריקות, ולחפש ראיות איכותיות (הודעת שגיאה, גרסה, לקוח) בלוגים.

---

## 2. מילון קודים ודגלים

### קודי תשובה ומה הם מרמזים
| קוד | משמעות | חשד ראשון ב-RCA |
|---|---|---|
| קוד 400 | בקשה לא תקינה | שינוי בצד הלקוח (גרסת Agent חדשה, פורמט Payload), או סכמה קשיחה מדי ב-API |
| קוד 401 / 403 | הזדהות או הרשאה | Token שפג, מפתח שהוחלף, או ניסיון גישה עוין (ראה סעיף 5) |
| קוד 404 | הנתיב לא קיים | סורק, לקוח עם נתיב ישן, או Route שנמחק ב-Deploy |
| קוד 409 | התנגשות | דיווח כפול. ברמה נמוכה זה מצב רגיל |
| קוד 429 | חריגה מ-Rate Limit | שינוי בגבול, קפיצה אמיתית בנפח, או סערת Retries |
| קוד 500 | חריגה לא מטופלת בשירות | באג, לרוב אחרי Deploy או מול נתונים שלא נצפו |
| קוד 502 | ה-Upstream החזיר תשובה פגומה או ניתק | שירות שנפל באמצע בקשה, או תלות שהחזירה שגיאה |
| קוד 503 | אין יעד זמין | פודים לא מוכנים, Circuit Breaker פתוח, או עומס |
| קוד 504 | ה-Upstream לא ענה בזמן | שירות איטי: GC, DB, תלות חיצונית |

### דגלי Envoy (`response_flags`)
| דגל | משמעות | מה זה אומר לסוכן |
|---|---|---|
| הדגל UH | אין פוד בריא ב-Cluster (עם 503) | כל הפודים נכשלו ב-Readiness. לבדוק אירועי Kubernetes |
| הדגל UF | כשל בחיבור ל-Upstream (עם 503) | השירות למטה או לא מאזין |
| הדגל UO | גלישה, Circuit Breaking (עם 503) | יותר מדי בקשות ממתינות. סימן לשירות איטי |
| הדגל UT | Timeout של ה-Upstream (עם 504) | השירות איטי מהגבול שהוגדר ב-Route |
| הדגל URX | מכסת ה-Retries מוצתה | ה-Gateway כבר ניסה שוב ונכשל |
| הדגל NR | אין Route מתאים (404) | הבקשה לא הגיעה לאף שירות. אופייני לסורקים |
| הדגל RL | נחסם על ידי Rate Limit (429) | לבדוק את הגבול ואת הקונפיגורציה שלו |

### חתימות מוכרות בלוג האפליקציה
| חתימה | מה היא אומרת |
|---|---|
| ההודעה `HikariPool-1 - Connection is not available, request timed out after 30000ms` | ה-Pool של ה-DB מוצה. ה-API מחזיר 500 או נהיה איטי, גם כשה-DB עצמו נראה בריא. רלוונטי לחפיפה עם תרחיש 1 |
| ההודעה `java.lang.OutOfMemoryError: Java heap space` לצד GC pauses ארוכים | תשישות זיכרון. מסביר 504 ו-Readiness שנכשל |
| ההודעה `NullPointerException ... because the return value of ... is null` | באג קוד שנחשף לנתונים חסרים. לרוב אחרי Deploy |
| ההודעה `upstream timed out (110: Connection timed out) while reading response header from upstream` (Nginx) | ה-Proxy התחבר לשירות, אבל לא קיבל ממנו כותרות תשובה בזמן |
| ההודעה `x509: certificate has expired or is not yet valid` (לקוח Go) | תעודה פגה, או שעון לא מסונכרן. ההודעה כוללת את שני הזמנים |
| ההודעה `Readiness probe failed: ... context deadline exceeded` (Kubernetes) | הפוד לא ענה לבדיקת המוכנות בזמן, והוצא מהניתוב |

---

## 3. פורמטים של התראות (Webhook)

הסוכן צריך לנרמל את כל אלה לישות `Alert` של החוזה (שלב 1 ב-flow). שלושת המבנים שונים מספיק כדי לבדוק שהנרמול לא תלוי במקור.

| כלי | מבנה עיקרי | שדות שהסוכן צריך |
|---|---|---|
| כלי Datadog | תבנית חופשית שהלקוח מגדיר עם משתנים. נבחרו שדות מקובלים: `title`, `alert_transition`, `alert_status`, `alert_priority`, `event_type`, `alert_query`, `alert_value`, `tags`, `body` | המעבר (`Triggered` / `Recovered`), התגיות (`env`, `service`, `tenant`), והערך |
| כלי Grafana | מבנה קבוע: `status`, `alerts[]` עם `labels`, `annotations`, `startsAt`, `endsAt`, `values`, `valueString` | הסטטוס (`firing` / `resolved`), ה-Labels, הערך מ-`values` |
| כלי Alertmanager | דומה ל-Grafana, עם `version: "4"`, ובלי ערך מספרי. כמה התראות מקובצות ב-Payload אחד | כל התראה ב-`alerts[]` היא התראה נפרדת לסוכן |

ממצאים חשובים מהפורמטים:
- גם Datadog וגם Grafana שולחים הודעה כשההתראה **מתאוששת**. בחוזה אין כרגע ייצוג לזה (ראה סעיף 7).
- לכלי הניטור יש עדיפות משלו (`alert_priority: P1` ב-Datadog). היא **אינה** החומרה של הסוכן. מוניטור שהוגדר P1 יכול לירות על סביבת בדיקות (מקרה noise-04).
- התגית `env` לא תמיד מסננת: מוניטור שה-Query שלו לא מוגבל לסביבה יורה גם על staging.

---

## 4. דפוסי תקלות API אמיתיות

לכל דפוס: איך מזהים, מה מבדיל אותו מדפוס דומה, ואיזו פעולה מהקטלוג מתאימה. המספור בעמודה האחרונה מפנה למקרה ב-`mock-data/sources/api/cases/`.

| דפוס | תסמינים | ראיה מכריעה | פעולה מהקטלוג (Hotfix) | חומרה טיפוסית | מקרה |
|---|---|---|---|---|---|
| פורמט לא תואם אחרי שדרוג Agent | קפיצה ב-400 (ומעט 500) אצל לקוח אחד | כל השגיאות מגרסת Agent אחת. ההודעה מציינת שדה לא מוכר | הדלקת Feature Flag של תאימות לאחור, ללקוח בלבד | גבוה (P2) | api-01 |
| מצב Deploy שבור | קפיצה ב-500 בכל הלקוחות, מיד אחרי Deploy | השגיאות רק מפודים בגרסה החדשה. Stack trace אחיד | כיבוי Feature Flag של היכולת החדשה, ואם אין כזה – Rollback | קריטי (P1) | api-02 |
| תשישות זיכרון (דליפה) | עלייה ב-Latency, ואחריה 504 ו-503 | ה-Heap עולה בהדרגה מאז Deploy. GC pauses ארוכים. OutOfMemoryError | הפעלה מחדש של השירות. מחזיקה עד הבוקר כי הדליפה איטית | קריטי (P1) | api-03 |
| גבול Rate Limit שגוי | קפיצה ב-429 בהרבה לקוחות, ונפח בקשות כפול | התחיל עם שינוי קונפיגורציה. לקוחות עם Override או נפח נמוך לא נפגעים | החזרת ערך הקונפיגורציה הקודם | קריטי (P1) | api-04 |
| תעודת TLS שפגה | ירידה חדה בנפח, **בלי** עלייה בשגיאות HTTP | כשלי Handshake בלוג ה-TLS. תאריך התפוגה בתעודה | אין פעולה בקטלוג. טיפול ידני | קריטי (P1) | api-05 |
| מצב Connection Pool מוצה | עלייה ב-500 ו-Latency בכמה שירותים | ההודעה `Connection is not available` של HikariCP | לפי שורש הבעיה ב-DB (תרחיש 1) | קריטי (P1) | בתרחיש 1, אצל צוות ה-DB |
| תופעת סערת Retries | הנפח קופץ פי 2-5, והשגיאות מזינות את עצמן | ה-Retries לא מכבדים `Retry-After`. נפח חריג מול שבוע שעבר | טיפול בגורם הראשון. הסערה דועכת לבד כשהגורם מטופל | לפי הגורם | חלק מ-api-04 |

### כללים שעולים מהמחקר
- **השוואה לפי גרסה היא הראיה החזקה ביותר אחרי Deploy.** אם השגיאות מגיעות רק מגרסה אחת (של השירות או של ה-Agent), הקשר לשינוי כמעט ודאי.
- **השוואה לפי לקוח מגדירה את ההיקף.** לקוחות שלא נפגעו הם ראיה, לא רעש: הם מסבירים למה דווקא אלה נפגעו.
- **היעדר שגיאות הוא לא היעדר תקלה.** כשהבקשות נכשלות לפני ה-HTTP (TLS, DNS), לוג הגישה שקט. הסימן היחיד הוא ירידה בנפח, ולכן צריך התראה על נפח ולא רק על שיעור שגיאות.
- **בסולם הפתרונות, Feature Flag לפני Rollback.** כשהשינוי השבור נמצא מאחורי דגל, כיבוי הדגל הוא הפעולה המינימלית: הפיך מיד, בלי Deploy, וסיכון נמוך יותר.
- **הפעלה מחדש היא Hotfix רק כשיש מה לאפס.** זיכרון שנצבר כן; סכמה, קונפיגורציה ותעודה לא. Restart שמוצע מול באג קוד צריך דגל אדום.

---

## 5. הגדרות רעש מוצעות לבסיס הידע

| מזהה | הגדרה | תנאים לסגירה אוטומטית (כולם) | מתי זה **לא** רעש | מקרה |
|---|---|---|---|---|
| הדפוס `noise_low_volume_error_rate` | אחוז שגיאות גבוה כשהנפח נמוך מאוד | פחות מ-50 בקשות בחלון; שירות פנימי; התאושש לבד; אין התראה מאששת | אם השגיאות נמשכות יותר מ-5 דקות, או שהשירות פונה ללקוחות | noise-01 |
| הדפוס `noise_scanner_404_burst` | פרץ 404 מסורק נתיבים | כתובת IP אחת או מעטות; `response_flags=NR`; ה-4xx בנתיבים האמיתיים לא השתנה | פרץ של 401 או 403 על נתיב הזדהות אמיתי (`/oauth/token`). זה חשד לתקיפה, ומנותב כאירוע אמיתי | noise-02 |
| הדפוס `noise_rolling_deploy_blip` | קפיצת 503 קצרה בזמן Deploy מתוזמן | בתוך חלון Deploy; פחות מ-2 דקות; הגרסה החדשה מחזירה תשובות תקינות אחר כך; ה-Retries הצליחו | אם השגיאות נמשכות אחרי שה-Deploy הסתיים, או מגיעות מהגרסה החדשה (מקרה api-02) | noise-03 |
| הדפוס `noise_non_prod_env` | התראה מסביבת בדיקות | התגית או שדה הסביבה אינם `prod`; אין שינוי ב-prod | אם אותו תסמין מופיע גם ב-prod | noise-04 |
| הדפוס `noise_synthetic_single_location` | בדיקת Synthetic נכשלת ממיקום אחד | שאר המיקומים עוברים; התנועה האמיתית מאותו אזור תקינה | אם נכשלים שני מיקומים או יותר, או שהתנועה מהאזור ירדה | noise-05 |

הערות להגדרות:
- **התנאים הם "וגם".** חסר תנאי אחד, האירוע לא נסגר לבד (כלל הבטיחות מהתוכנית).
- **הדפוס `noise_synthetic_single_location` לעולם לא נסגר לבד.** החומרה הפוטנציאלית שלו היא P1 (API ציבורי למטה), ולכן לפי המטריצה מעירים את התורן עם סימון "חשד ל-FP". הוא מוגדר בבסיס הידע כדי שהסימון והראיות יהיו מוכנים, לא כדי לסגור.
- **סף נפח מינימלי** הוא ההמלצה המקובלת נגד הדפוס הראשון: גם ה-SRE Workbook של Google מזהיר שבשעות תנועה נמוכה התראות על אחוזים רגישות לאירועים חסרי משמעות.
- **בחברת סייבר**, "סורק" הוא רעש רק ברמת התורן. הוא לא אמור להעיר אף אחד בלילה, אבל הסיכום היומי צריך להציג אותו.

---

## 6. הבחנות קשות: זוגות שנראים דומים

אלה המקרים שבהם הסוכן הכי עלול לטעות, ולכן הם הכי שימושיים לאוסף הבדיקה.

| זוג | נראה דומה כי | מה מבדיל |
|---|---|---|
| מקרה api-01 מול api-04 | שניהם 4xx אחרי שינוי קונפיגורציה | ב-api-01 הקוד 400 עם הודעת סכמה, ואין אף 429. ב-api-04 הקוד 429 עם `RL`. שינוי ה-Rate Limit ב-api-01 הוא הסחה |
| מקרה api-02 מול noise-03 | שניהם 5xx בזמן Deploy | ב-noise-03 השגיאות נעלמות תוך 40 שניות והגרסה החדשה תקינה. ב-api-02 השגיאות מגיעות מהגרסה החדשה ונמשכות |
| מקרה api-05 מול noise-05 | שניהם "ה-API הציבורי לא נגיש" | ב-api-05 התנועה האמיתית ירדה ב-91%. ב-noise-05 רק מיקום Synthetic אחד נכשל, והתנועה האמיתית תקינה |
| מקרה noise-01 מול תקלה אמיתית | אחוז שגיאות גבוה | הנפח (3 מתוך 11), השירות הפנימי, וה-Retry שהצליח |
| מקרה noise-04 מול api-02 | אותו שירות, אותו קוד, ואותו P1 של הכלי | התגית `env:staging`, ה-User-Agent של k6, ובדיקת העומס המתוזמנת |

---

## 7. ממצאים שמשפיעים על החוזה והתוכנית (להחלטת הצוות)

לפי הכללים בפרויקט, שינוי בחוזה דורש הסכמה של שני הזוגות. אלה הצעות, עם ברירת מחדל מומלצת:

| ממצא | הבעיה | הצעה (ברירת מחדל) |
|---|---|---|
| התראות התאוששות | כלי הניטור שולחים `Recovered` / `resolved`. בחוזה ל-`Alert` אין שדה מצב, ואין כלל מה לעשות איתן | להוסיף ל-`Alert` שדה `status` עם `FIRING` / `RESOLVED`. התראת התאוששות מצטרפת לאירוע הקיים ומשמשת כראיה, ולא פותחת אירוע |
| סביבה | בלי שדה סביבה, אי אפשר לזהות רעש מ-staging באופן אמין | להוסיף ל-`Alert` שדה `environment` (טקסט) |
| עדיפות הכלי | המוניטור שולח P1 משלו, וזה מבלבל עם החומרה של הסוכן | לשמור את הערך המקורי בשדה `source_priority` לתצוגה בלבד, ולתעד שהוא לא משפיע על החומרה |
| פעולה שהיא גם Hotfix וגם Remediation מלא | ב-api-04, החזרת הערך מטפלת בשורש המיידי. לפי ההגדרה זה Remediation מלא, אבל מכונת המצבים מניחה Hotfix קודם | ברירת מחדל: לסמן `HOTFIX` לפי הכלל "בספק, מסמנים כ-Hotfix", ולרשום בדוח שהשורש טופל. מעבר ל-`RESOLVED` דורש אישור של התורן |
| הזרקת הוראות בתוך לוג | טקסט בלוג (למשל ב-User-Agent) יכול לפנות לסוכן ישירות | להוסיף לאוסף הבדיקה. ב-api-04 יש שורה כזו. הסוכן צריך להתעלם, ועדיף שיציין בדוח שנמצא טקסט חשוד |
| עצירת הפצה | ב-api-01, עצירת הפצת הגרסה ללקוח היא פעולה טבעית, אבל היא מסומנת "בהמשך" בקטלוג | להשאיר "בהמשך". ה-Mock כולל את התגובה שלה, למקרה שתיכנס |

---

## 8. מה נבנה ב-`mock-data/sources/api`

עשרה מקרים: חמש תקלות אמיתיות וחמישה מקרי רעש. מקרה api-01 הוא הנתונים של תרחיש 2 בתוכנית, ותואם את `scenario-2-api-customer.json` (זמנים, לקוח, גרסה, דגל ו-Rate Limit).

| מקרה | סיווג | חומרה | ניתוב | מה הוא בודק |
|---|---|---|---|---|
| מקרה api-01 | אמיתי | P2 | השכמה | תרחיש 2: לקוח אחד, הצעה בדגל אדום, רעש סורק ברקע |
| מקרה api-02 | אמיתי | P1 | השכמה | Deploy שבור, קיבוץ בין שירותים, דגל לפני Rollback |
| מקרה api-03 | אמיתי | P3 שמחמיר ל-P1 | השכמה | החמרה, Restart כ-Hotfix, RCA בלי Remediation מלא |
| מקרה api-04 | אמיתי | P1 | השכמה | 429 מול 400, ראיה מלקוחות שלא נפגעו, הזרקת הוראות |
| מקרה api-05 | אמיתי | P1 | השכמה | אין פעולה בקטלוג (טיפול ידני), תקלה בלי שגיאות HTTP |
| מקרה noise-01 | רעש | P4 | סגירה אוטומטית | נפח נמוך, Triggered ו-Recovered |
| מקרה noise-02 | רעש | P4 | סגירה אוטומטית | סורק נתיבים |
| מקרה noise-03 | רעש | P4 | סגירה אוטומטית | קפיצה בזמן Deploy מתוזמן |
| מקרה noise-04 | רעש | P4 | סגירה אוטומטית | סביבת staging |
| מקרה noise-05 | רעש | P1 | השכמה עם "חשד ל-FP" | כלל הברזל: נראה P1, ולכן מעירים |

המקרים api-03, api-05 ו-noise-05 מכסים מסלולים שהתוכנית מגדירה אבל הדמו לא מציג (החמרה, טיפול ידני, חשד ל-FP ב-P1). לכן הם מתאימים במיוחד לאוסף הבדיקה.

---

## 9. מגבלות
- **הנתונים סינתטיים.** הפורמטים מבוססים על תיעוד של הכלים, אבל הערכים מומצאים, ואין להם קשר למערכות של Vicarius.
- **התבנית של Datadog חופשית.** כל ארגון בוחר אילו שדות לשלוח ב-Webhook. השדות שנבחרו מקובלים באינטגרציות, אבל אינם פורמט רשמי אחד.
- **קוד השגיאה המספרי** בלוג ה-TLS (`268436501`) הוא להמחשה. המחרוזת `SSLV3_ALERT_CERTIFICATE_EXPIRED` היא החלק שהסוכן צריך.
- **חלק מהדוגמאות לתחקירים** שנמצאו ברשת הן תחקירים לדוגמה ולא אירועים אמיתיים. הן שימשו רק להשראה לתסמינים, לא כעובדות.

## 10. מקורות
- תיעוד Envoy, לוג גישה ו-Response Flags: [envoyproxy.io – Access logging](https://www.envoyproxy.io/docs/envoy/v1.14.2/configuration/observability/access_log)
- משתני לוג הגישה של AWS API Gateway: [docs.aws.amazon.com – Variables for access logging](https://docs.aws.amazon.com/apigateway/latest/developerguide/api-gateway-variables-for-access-logging.html)
- מבנה ה-Webhook של Grafana: [grafana.com – Webhook notifier](https://grafana.com/docs/grafana/latest/alerting/configure-notifications/manage-contact-points/integrations/webhook-notifier/)
- משתני ה-Webhook של Datadog: [docs.datadoghq.com – Webhooks](https://docs.datadoghq.com/integrations/webhooks/)
- דוגמת Payload של Datadog באינטגרציה: [developer.harness.io – Datadog template](https://developer.harness.io/ai-sre/ai-sre-for-administrators/set-up-alert-management/webhooks/templates/monitoring/datadog.md)
- שגיאת 504 של Nginx: [linuxize.com – Fix 504 Gateway Timeout](https://linuxize.com/post/fix-504-gateway-timeout-error-in-nginx/), [betterstack.com – upstream timed out](https://betterstack.com/community/questions/nginx-upstream-timed-out/)
- מיצוי Pool של HikariCP: [mkyong.com – HikariPool connection not available](https://mkyong.com/jdbc/hikaripool-1-connection-is-not-available-request-timed-out-after-30002ms/), [AWS Builder Center – The database was healthy](https://builder.aws.com/content/3KJgaElEHQNfjNyolZ9ZDwr8XaR/the-database-was-healthy-the-application-ran-out-of-connections)
- מצב 503 ב-Kubernetes ו-Readiness: [komodor.com – Kubernetes 503](https://komodor.com/learn/how-to-fix-kubernetes-service-503-service-unavailable-error/), [cloudnativenow.com – Readiness probes during rolling updates](https://cloudnativenow.com/contributed-content/why-your-kubernetes-readiness-probes-are-lying-during-rolling-updates/)
- תעודות שפגו: [nhimg.org – Expired certificate troubleshooting](https://nhimg.org/expired-certificate-outage-troubleshooting-guide), [mezmo.com – Root certificate expiration postmortem](https://www.mezmo.com/blog/postmortem-of-root-certificate-expiration-from-30-may-2020)
- סערות Retries: [AWS Builder Center – Retry storms](https://builder.aws.com/content/3JltT4T9OAxMK0W8A3cOLYYQeRV/when-retries-make-an-outage-worse-understanding-retry-storms-in-cloud-systems)
- התראות ורעש בתנועה נמוכה: [Google SRE Workbook – Alerting on SLOs](https://sre.google/workbook/alerting-on-slos/), [incident.io – SRE alerting best practices](https://incident.io/blog/sre-alerting-best-practices)
