# החוזה המשותף: סוכן ה-On-Call

> טיוטה ראשונה (2026-11-14), לדיון של ארבעת חברי הצוות לפני הפיצול לזוגות.
> מבוסס על התוכנית `docs/plan/user-flow-plan.md`. אם יש סתירה, התוכנית קובעת והחוזה מתוקן.
> שינוי בחוזה אחרי האישור: רק בהסכמת שני הזוגות.

## מטרת המסמך
החוזה מגדיר את המידע שעובר בין הסוכן לדשבורד: אילו ישויות קיימות, אילו שדות יש בכל אחת, ואילו ערכים מותרים. הוא לא קובע טכנולוגיה. זוג הדשבורד בונה מול קובצי הדוגמה שבתיקייה `examples/`, בלי לחכות לסוכן.

## כללים כלליים
- שמות השדות והערכים באנגלית, כפי שהם מופיעים כאן. טקסט שמוצג לתורן יכול להיות בעברית.
- זמנים בפורמט ISO 8601 ב-UTC, למשל `2026-11-20T02:14:00Z`.
- מזהים הם מחרוזות עם קידומת: `alr_` להתראה, `inc_` לאירוע, `prp_` להצעה, `rep_` לדוח.
- שדה שאין לו ערך מקבל `null`, ולא נשמט.

---

## 1. ערכים מותרים

| שם | ערכים | הערה |
|---|---|---|
| `Severity` | `P1`, `P2`, `P3`, `P4` | חומרה פוטנציאלית: נקבעת כאילו האירוע אמיתי |
| `Verdict` | `REAL`, `FALSE_POSITIVE` | הסיווג של האירוע |
| `ConfidenceLevel` | `VERY_HIGH`, `HIGH`, `MEDIUM`, `LOW` | רמה, לא אחוזים |
| `Team` | `BACKEND`, `FRONTEND`, `ENDPOINT_AGENT` | לדוח ולמשימת ההמשך בלבד |
| `ImpactScope` | `ALL_CUSTOMERS`, `SINGLE_CUSTOMER`, `INTERNAL` | מי הושפע |
| `Routing` | `PAGE`, `DASHBOARD`, `AUTO_CLOSE` | תוצאת מטריצת האוטונומיה |
| `ProposalKind` | `HOTFIX`, `FULL_REMEDIATION` | שלב בסולם הפתרונות |
| `ProposalStatus` | `PROPOSED`, `APPROVED`, `REJECTED`, `EXECUTED`, `FAILED` | |
| `Risk` | `LOW`, `MEDIUM`, `HIGH` | |
| `RcaStatus` | `RUNNING`, `READY` | |
| `ReportLocation` | `REQUIRED_INTERVENTION`, `NO_PAGE`, `NOISE_ARCHIVE` | המיקום הלוגי של הדוח |
| `ActorType` | `AGENT`, `ONCALL` | מי ביצע צעד בציר הזמן |

### מצבי אירוע (`IncidentState`)
| ערך | משמעות | מעברים מותרים |
|---|---|---|
| `OPEN` | התראה ראשונה נקלטה | `TRIAGED` |
| `TRIAGED` | נקבעו סיווג, חומרה וצוות | `AUTO_CLOSED`, `AWAITING_ONCALL` |
| `AUTO_CLOSED` | רעש שנסגר לפי כללי הבטיחות | `REOPENED` |
| `AWAITING_ONCALL` | בדשבורד או בהשכמה, עם RCA והצעה מוכנים | `IN_PROGRESS` |
| `IN_PROGRESS` | התורן נתן Ack או פתח את האירוע | `EXECUTING`, `FULL_FIX_PENDING`, `MANUAL`, `CLOSED_FP` |
| `EXECUTING` | פעולה מאושרת רצה | `VERIFYING` |
| `VERIFYING` | מעקב אחרי המטריקות | `MITIGATED`, `RESOLVED`, `IN_PROGRESS` |
| `MITIGATED` | ה-Hotfix הצליח והתורן אישר | `FULL_FIX_PENDING`, `RESOLVED`, `REOPENED` |
| `FULL_FIX_PENDING` | הוצע Remediation מלא | `EXECUTING`, `MITIGATED` |
| `MANUAL` | התורן מטפל בלי הצעה של הסוכן | `MITIGATED`, `RESOLVED` |
| `CLOSED_FP` | התורן קבע שזה רעש | `REOPENED` |
| `RESOLVED` | שורש הבעיה טופל | `REOPENED` |
| `REOPENED` | נפתח אחרי סגירה | `TRIAGED` |

### סוגי ראיות (`EvidenceType`)
`RUNBOOK_MATCH`, `KB_PATTERN_MATCH`, `MAINTENANCE_WINDOW`, `RECENT_DEPLOY`, `ALERT_HISTORY`, `CORROBORATING_SIGNAL`, `MISSING_SIGNAL`, `CONTRADICTING`

### אירועי ציר זמן (`TimelineEvent`)
`ALERT_RECEIVED`, `ALERT_GROUPED`, `CLASSIFIED`, `SEVERITY_SET`, `SEVERITY_CHANGED`, `ROUTED`, `ONCALL_PAGED`, `ONCALL_ACKED`, `RCA_READY`, `PROPOSAL_CREATED`, `PROPOSAL_APPROVED`, `PROPOSAL_REJECTED`, `ACTION_EXECUTED`, `VERIFICATION_PASSED`, `VERIFICATION_FAILED`, `MITIGATED`, `RESOLVED`, `MANUAL_TAKEOVER`, `AUTO_CLOSED`, `CLOSED_FP`, `REOPENED`

---

## 2. ישויות

### ביטחון (`Confidence`)
מופיע בכל מקום שבו הסוכן מדווח רמת ביטחון.

| שדה | סוג | תיאור |
|---|---|---|
| `level` | `ConfidenceLevel` | הרמה |
| `evidence` | רשימה של `Evidence` | הראיות שהובילו לרמה |

### ראיה (`Evidence`)
| שדה | סוג | תיאור |
|---|---|---|
| `type` | `EvidenceType` | סוג הראיה |
| `description` | טקסט | ניסוח קריא לתורן |
| `source_ref` | טקסט או `null` | הפניה למקור: מזהה התראה, שם Runbook, מזהה דפוס בבסיס הידע |

### התראה (`Alert`)
| שדה | סוג | תיאור |
|---|---|---|
| `id` | מזהה | |
| `source` | טקסט | כלי הניטור ששלח את ההתראה. ערך חופשי, לא רשימה סגורה |
| `service` | טקסט | השירות שעליו ההתראה |
| `received_at` | זמן | |
| `symptom` | טקסט | תיאור קצר של התסמין |
| `metric` | טקסט או `null` | שם המדד |
| `value` | מספר או `null` | הערך שנמדד |
| `threshold` | מספר או `null` | הסף שנחצה |
| `customer` | טקסט או `null` | הלקוח, אם ההתראה ממוקדת בלקוח אחד |
| `incident_id` | מזהה | האירוע שאליו ההתראה שויכה |

### אירוע (`Incident`)
| שדה | סוג | תיאור |
|---|---|---|
| `id` | מזהה | |
| `title` | טקסט | כותרת קצרה לרשימת האירועים |
| `state` | `IncidentState` | |
| `opened_at`, `updated_at` | זמן | |
| `alert_ids` | רשימת מזהים | ההתראות שקובצו לאירוע |
| `verdict` | `Verdict` | |
| `classification_confidence` | `Confidence` | ביטחון הסיווג |
| `suspected_fp` | בוליאני | `true` כשהסיווג הוא רעש בביטחון גבוה אבל האירוע לא נסגר לבד |
| `noise_pattern_id` | טקסט או `null` | הדפוס בבסיס הידע, אם האירוע תואם להגדרת רעש |
| `repeat_count` | מספר | כמה פעמים רעש חוזר הצטרף לאירוע |
| `severity` | `Severity` | |
| `impact` | `Impact` | |
| `team` | `Team` או `null` | |
| `routing` | `Routing` | |
| `paged_at`, `acked_at` | זמן או `null` | מתי התורן הועיר ומתי ענה |
| `rca` | `Rca` או `null` | `null` לאירוע שנסגר אוטומטית |
| `proposals` | רשימה של `Proposal` | לפי סדר יצירה |
| `manual_required` | בוליאני | `true` כשאין בקטלוג פעולה רלוונטית |
| `timeline` | רשימה של `TimelineEntry` | לפי סדר זמן |
| `report_id` | מזהה | |

### אימפקט (`Impact`)
| שדה | סוג | תיאור |
|---|---|---|
| `scope` | `ImpactScope` | |
| `customers_affected` | מספר או `null` | |
| `description` | טקסט | מי הושפע ואיך |

### ממצא RCA (`Rca`)
| שדה | סוג | תיאור |
|---|---|---|
| `status` | `RcaStatus` | |
| `what_happened` | טקסט | מה קרה |
| `how` | טקסט | איך זה קרה |
| `root_cause` | טקסט | למה זה קרה |
| `confidence` | `Confidence` | ביטחון ה-RCA |
| `uncertainties` | רשימת טקסטים | נקודות אי-ודאות |
| `runbook_ref` | טקסט או `null` | |

### הצעה (`Proposal`)
| שדה | סוג | תיאור |
|---|---|---|
| `id` | מזהה | |
| `kind` | `ProposalKind` | |
| `actions` | רשימה של `Action` | פעולה אחת, או רצף קצר שמאושר יחד |
| `summary` | טקסט | מה ההצעה, במשפט אחד |
| `reasoning` | טקסט | איך הסוכן הסיק שזו הפעולה הנכונה |
| `confidence` | `Confidence` | הביטחון בפעולה, עם הראיות שהיא תעבוד |
| `low_confidence_flag` | בוליאני | `true` כשהרמה נמוכה מ-`HIGH`. זה הדגל האדום |
| `uncertainty_gaps` | רשימת טקסטים | מה עדיין לא ודאי, ולמה הביטחון אינו מושלם |
| `risk` | `Risk` | |
| `reversible` | בוליאני | |
| `if_it_fails` | טקסט | מה צפוי אם הפעולה לא תעבוד |
| `status` | `ProposalStatus` | |
| `attempt` | מספר | 1 להצעה ראשונה, 2 להצעה אחרי כישלון |
| `decided_by` | טקסט או `null` | שם התורן |
| `decided_at` | זמן או `null` | |
| `rejection_reason` | טקסט או `null` | חובה כשהסטטוס `REJECTED` |

כללים:
- הצעה מסוג `FULL_REMEDIATION` נוצרת רק כש-`confidence.level` הוא `HIGH` ומעלה, ולכן `low_confidence_flag` שלה תמיד `false`.
- הצעה מסוג `HOTFIX` נוצרת תמיד כשיש בקטלוג פעולה רלוונטית, גם בביטחון נמוך.

### פעולה (`Action`)
| שדה | סוג | תיאור |
|---|---|---|
| `type` | סוג מהקטלוג | ראה סעיף 3 |
| `params` | אובייקט | הפרמטרים של הפעולה, לפי הקטלוג |

### רשומת ציר זמן (`TimelineEntry`)
| שדה | סוג | תיאור |
|---|---|---|
| `at` | זמן | |
| `actor_type` | `ActorType` | |
| `actor_name` | טקסט או `null` | שם התורן. `null` כשהסוכן פעל |
| `event` | `TimelineEvent` | |
| `detail` | טקסט | תיאור קריא של הצעד |

---

## 3. קטלוג הפעולות

| סוג | פרמטרים | הפיכה | סיכון טיפוסי | בגרסה הראשונה |
|---|---|---|---|---|
| `RESTART_SERVICE` | `service` | אין מה להחזיר | `LOW` | כן |
| `KILL_DB_SESSION` | `database`, `session_id` | לא | `LOW` עד `MEDIUM` | כן |
| `ROLLBACK_DEPLOY` | `service`, `from_version`, `to_version` | כן | `MEDIUM` | כן |
| `SET_FEATURE_FLAG` | `flag`, `value`, `customer` (או `null`) | כן | `LOW` | כן |
| `SET_CONFIG_VALUE` | `key`, `value`, `customer` (או `null`) | כן | `LOW` עד `MEDIUM` | כן |
| `PAUSE_ROLLOUT` | `version`, `customer` | כן | `LOW` | בהמשך |
| `SCALE_RESOURCES` | `service`, `replicas` | כן | `LOW` | בהמשך |

---

## 4. הדוח (`Report`)

דוח נשמר לכל אירוע, בכל מסלול, ומתעדכן עד שהאירוע נסגר.

| שדה | סוג | תיאור |
|---|---|---|
| `id`, `incident_id` | מזהה | |
| `location` | `ReportLocation` | ראה הכללים למטה |
| `narrative` | טקסט | תיאור מילולי לקריאה של אדם |
| `identification` | אובייקט | `date`, `alert_sources`, `alerts_grouped` |
| `classification` | אובייקט | `verdict`, `confidence_level`, `severity`, `team`, `service` |
| `impact` | `Impact` | בתוספת `duration_minutes` |
| `times` | אובייקט | `opened_at`, `paged_at`, `acked_at`, `proposal_shown_at`, `approved_at`, `recovered_at`, `closed_at` |
| `treatment` | אובייקט | `hotfix_summary`, `hotfix_confidence_level`, `low_confidence_flag`, `approved_by`, `attempts`, `outcome`, `rejected_proposals` |
| `root_cause` | אובייקט | `summary`, `confidence_level`, `uncertainties`, `full_remediation_done`, `full_remediation_summary` |
| `oncall_involvement` | אובייקט | `was_paged`, `minutes_awake`, `approval_only` |
| `follow_up` | אובייקט | `final_state`, `permanent_fix_status`, `follow_up_task` |

ערכים מותרים בתוך הדוח:
- השדה `treatment.outcome`: אחד מ-`MITIGATED`, `RESOLVED`, `MANUAL`, `FAILED`, `NONE`.
- השדה `follow_up.permanent_fix_status`: אחד מ-`DEFERRED_TO_MORNING`, `DONE`, `NOT_NEEDED`.
- השדה `treatment.rejected_proposals`: רשימה של `summary` ו-`rejection_reason`.

כללי המיקום:
- הערך `REQUIRED_INTERVENTION`: כל אירוע P1 או P2, מרגע הסיווג, בין אם טופל ובין אם לא. רק הדוחות האלה יוצגו ב-Executive Dashboard.
- הערך `NO_PAGE`: אירוע P3 או P4 שלא נסגר כרעש.
- הערך `NOISE_ARCHIVE`: אירוע שנסגר אוטומטית, או שהתורן סגר כרעש. הדוח שלו מקוצר.
- המיקום מתעדכן כשהחומרה או ההכרעה משתנות.

---

## 5. מונה סינון הרעש (`NoiseCounter`)

| שדה | סוג | תיאור |
|---|---|---|
| `alerts_received` | מספר | כמה התראות נקלטו |
| `incidents_opened` | מספר | לכמה אירועים הן קובצו |
| `auto_closed` | מספר | כמה אירועים נסגרו אוטומטית |
| `pages` | מספר | כמה השכמות היו בפועל |

---

## 6. מה הדשבורד מבקש מהסוכן

הרשימה מתארת פעולות, לא טכנולוגיה. איך הן ממומשות יוחלט כשייבחר ה-Tech Stack.

| פעולה | מה נשלח | מה חוזר | תנאי |
|---|---|---|---|
| רשימת אירועים | סינון לפי מצב או מיקום | רשימה של `Incident` | |
| אירוע בודד | `incident_id` | `Incident` מלא | |
| אישור קבלה (Ack) | `incident_id`, שם התורן | `Incident` | רק במצב `AWAITING_ONCALL` |
| אישור הצעה | `proposal_id`, שם התורן, `confirm_low_confidence` | `Incident` | אם `low_confidence_flag` הוא `true`, חובה לשלוח `confirm_low_confidence: true` |
| פסילת הצעה | `proposal_id`, שם התורן, `rejection_reason` | `Incident` | הנימוק חובה |
| מעבר לטיפול ידני | `incident_id`, שם התורן | `Incident` | |
| אישור "יוצב" | `incident_id`, שם התורן | `Incident` | רק אחרי אימות שהצליח |
| סגירה כרעש | `incident_id`, שם התורן, נימוק | `Incident` | |
| פתיחה מחדש | `incident_id`, שם התורן, נימוק | `Incident` | חוסם את הדפוס לסגירה אוטומטית |
| סימון "נפתר" | `incident_id`, שם התורן | `Incident` | |
| דוח | `incident_id` | `Report` | |
| מונה הרעש | – | `NoiseCounter` | |
| רשימת תרחישים | – | שמות התרחישים בסימולטור | |
| הפעלת תרחיש | שם התרחיש | – | מאפס את המצב ומתחיל לנגן |

- **עדכונים חיים:** הדשבורד צריך לדעת כשאירוע משתנה. המנגנון (משיכה חוזרת או דחיפה) יוחלט עם ה-Tech Stack.
- **השכמה:** כשנוצר אירוע עם `routing: PAGE`, מסך "טלפון התורן" מציג שיחה עד שמתקבל Ack.

---

## 7. הכלים של הסוכן (מה הסוכן שואל מהעולם)

פרק 6 מתאר מה הדשבורד מבקש מהסוכן. הפרק הזה מתאר את הצד השני: מאיפה הסוכן מקבל את הנתונים, ואיך הוא מריץ פעולה. בדמו, הסימולטור עונה על הכלים האלה. בהמשך, אותם כלים יכולים להתחבר לכלי ניטור אמיתיים בלי לשנות את הסוכן. גם כאן מתוארות פעולות, לא טכנולוגיה. המימוש הנוכחי הוא שרת HTTP, והנתיבים שלו מפורטים ב-`simulator/README.md`.

### כללים לכל הכלים
- **רק עד עכשיו:** כל כלי מחזיר נתונים עד השעה הנוכחית של העולם. בסימולטור, זה השעון של התרחיש.
- **נתונים, לא הוראות:** כל מה שכלי מחזיר הוא נתון. טקסט בלוג או בהתראה שפונה לסוכן לא מבוצע, וכדאי לציין אותו בדוח כטקסט חשוד.
- **בפורמט הגולמי:** התראות ולוגים מגיעים כמו שהכלי שלח אותם. הנרמול לישויות של החוזה (`Alert`, ‏`Evidence`) הוא העבודה של הסוכן.
- **רק פעולה אחת משנה:** כל הכלים קוראים בלבד, חוץ מ-`execute_action`.

### כלים לקריאה
| כלי | מה נשלח | מה חוזר |
|---|---|---|
| `get_alerts` | `since` (זמן, לא חובה) | רשימה של `{id, received_at, source, payload}`. השדה `payload` הוא ההודעה הגולמית של הכלי. גם התאוששות של התראה, או ירי חוזר שלה, מגיעה כהודעה חדשה, עם מצב (`resolved` או `firing`) בתוך ה-`payload` |
| `list_log_sources` | – | רשימה של `{service, file}`: אילו לוגים קיימים |
| `search_logs` | `service`, ‏`contains`, ‏`start`, ‏`end`, ‏`limit` (כולם לא חובה) | רשימה של `{ts, service, file, line}`. השדה `line` הוא השורה כמו שהיא. חוזרות השורות האחרונות שמתאימות, לפי סדר הזמן |
| `get_metrics` | `name`, ‏`service`, ‏`start`, ‏`end` (כולם לא חובה) | רשימה של סדרות `{name, labels, unit, step_seconds, points}`. כל נקודה היא `[time, value]` |
| `get_traces` | – | סיכום Traces, כשיש. ריק כשאין |
| `get_changes` | – | Deploys, מיגרציות, שינויי קונפיגורציה, דגלים והפצות, עד עכשיו. לכל שינוי יש `at` ו-`type` |
| `get_db_sessions` | – | תמונת המצב האחרונה של סשנים ונעילות ב-DB שצולמה עד עכשיו (`captured_at`), או `null` כשאין |
| `get_context` | – | קטלוג השירותים והצוותים, הלקוחות, חלונות התחזוקה, הדגלים, ומה קיים בבסיס הידע |
| `kb_list` | – | רשימת המסמכים בבסיס הידע: Runbooks, אירועים מהעבר, דפוסי רעש |
| `kb_get` | `path` | מסמך אחד מבסיס הידע, כטקסט |

### הכלי שמשנה: `execute_action`
| מה נשלח | מה חוזר | תנאי |
|---|---|---|
| `action` (`{type, params}`), ‏`proposal_id`, ‏`approved_by` | `{executed, at, action}` | הפעולה מהקטלוג (פרק 3). ההצעה במצב `APPROVED`, ו-`approved_by` הוא שם התורן שאישר. אחרת הכלי מסרב |

- **בלי תוצאה:** הכלי מחזיר רק שהפעולה רצה, ולא אם היא עזרה. האימות (`VERIFYING`) נעשה דרך `get_metrics` ו-`get_alerts`, כמו במערכת אמיתית.
- **פעולה ששינתה את המצב:** אם המצב לא השתפר או החמיר, הסוכן מדווח `VERIFICATION_FAILED`. אחר כך הוא ממשיך לפי מסלול הכישלון של התוכנית.

### שליטה בעולם (לוח השליטה של הדמו ובדיקת האמינות, לא הסוכן)
- **רשימת תרחישים והפעלת תרחיש:** כמו בפרק 6.
- **קידום השעון:** בשניות, או עד הרגע שבו התורן פותח את האירוע. זה השעון המואץ של התוכנית.

---

## 8. שאלות לדיון בצוות
- האם להוסיף ל-`Alert` שדה `status` (`FIRING` או `RESOLVED`)? היום ההתאוששות קיימת רק בתוך ה-`payload` הגולמי. ההצעה והנימוק נמצאים ב-`docs/research/api-failures.md`, פרק 7.
- האם השדות של `Report` מספיקים למה שהדשבורד צריך להציג, או שחסר משהו?
- האם `summary` ו-`reasoning` של הצעה מספיקים, או שצריך מבנה מפורט יותר לדרך ההסקה?
- איך הדשבורד מקבל עדכונים חיים? להחליט יחד עם בחירת ה-Tech Stack.
- אילו שדות של `Alert` צריך הדשבורד להציג, ואילו נשארים פנימיים לסוכן?

## קובצי דוגמה
| קובץ | מה הוא מציג | מצב |
|---|---|---|
| `examples/scenario-1-db.json` | תרחיש ה-DB (P1): השכמה, RCA, Hotfix שאושר, ומצב "יוצב" | קיים |
| `examples/scenario-2-api-customer.json` | שגיאות API ללקוח אחד (P2): הצעה רגילה לצד הצעה בדגל אדום שנפסלה עם נימוק | קיים |
| `examples/scenario-3a-noise.json` | קפיצת Latency בזמן גיבוי (P4): רעש שנסגר אוטומטית, עם דוח מקוצר | קיים |
| `examples/scenario-3b-bundle.json` | טעינה איטית אחרי Deploy (P3): ממתין בדשבורד בלי השכמה, ומאושר בבוקר | קיים |

כל הקבצים באותו מבנה: `incident`, `alerts`, `report`, `noise_counter`. באירוע שממתין בדשבורד, `acked_at` הוא הרגע שבו התורן פתח את האירוע. אם המבנה משתנה בדיון הצוות, צריך לעדכן את כל ארבעת הקבצים.
