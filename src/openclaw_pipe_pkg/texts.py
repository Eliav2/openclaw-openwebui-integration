# ------------------------------------------------------------------
# BUILD FRAGMENT -- do not edit the built openclaw_pipe.py directly.
# Source of truth: src/openclaw_pipe_pkg/<module>.py + build.py
# ------------------------------------------------------------------
# What the Pipe itself shows a user (status lines, notes in a reply, its own
# card labels), in the user's Open WebUI language (ELI-512). One table: a new
# line goes here, never as a literal at its call site.
#
# The language is Open WebUI's `{{USER_LANGUAGE}}` variable, which its page
# sends with every chat request from the UI locale it keeps in the browser
# (`localStorage.locale`, e.g. `he-IL`; `en-US` when unset). A reply written
# with no request behind it (a turn writer after a restart, a cron wake) uses
# the language of that user's last request (`ui_lang_of`).
#
# Hebrew is for people who are not developers: plain words, no "gateway",
# "run" or "agent", and a status line short enough for one line on a 390 px
# phone (UI_STATUS_MAX_CHARS).

UI_LANG_DEFAULT = "en"
UI_LANG_HEBREW = "he"
UI_LANG_VAR = "{{USER_LANGUAGE}}"
# A status row is clamped to one line by Open WebUI: at 390 px about this many characters fit.
UI_STATUS_MAX_CHARS = 44

UI_TEXT = {
    "thread_controls": {"en": "Open Claw in the main chat to use these controls.",
                        "he": "כדי להשתמש בפקדים האלה יש לפתוח את Claw בשיחה הראשית."},
    "thread_open": {"en": "Open thread", "he": "פתיחת השרשור"},
    "thread_done": {"en": "Done.", "he": "המשימה הושלמה."},
    "thread_failed": {"en": "The task failed.", "he": "המשימה נכשלה."},
    "thread_stopped": {"en": "The task was stopped.", "he": "המשימה הופסקה."},
    "thread_timeout": {"en": "The task timed out.", "he": "תם הזמן לביצוע המשימה."},
    "thread_stopping": {"en": "Stopping…", "he": "מפסיק…"},
    "thread_gap_stop": {
        "en": "Stop not confirmed. This task may continue while it waits for another task. "
              "Stop the other task first, then stop this one again when it runs.",
        "he": "העצירה לא אושרה. המשימה עשויה להמשיך אחרי ההמתנה למשימה אחרת. "
              "יש לעצור קודם את המשימה האחרת, ואז לעצור שוב את זו כשהיא חוזרת לפעול."},
    "thread_read_only": {
        "en": "This thread only shows the task's progress. To send it something, write in the main chat.",
        "he": "השרשור הזה רק מציג את התקדמות המשימה. כדי לכתוב לה, כתבו בצ'אט הראשי.",
    },
    "thread_stop_uncertain": {"en": "The task could not be stopped. It may still be running.",
                              "he": "לא ניתן היה לעצור את המשימה. ייתכן שהיא עדיין פועלת."},
    "thread_unread": {"en": "The task ended, but its result could not be read.",
                      "he": "המשימה הסתיימה, אך לא ניתן לקרוא את התוצאה."},
    "thread_disconnected": {"en": "Lost contact with the task. It may still be running.",
                            "he": "הקשר עם המשימה נותק. ייתכן שהיא עדיין פועלת."},
    "thread_interim": {"en": "Interrupted; it may continue.", "he": "המשימה נקטעה; ייתכן שתמשיך."},
    "thread_gone": {"en": "Ended; result unknown.", "he": "המשימה הסתיימה; התוצאה אינה ידועה."},
    "thread_lost": {"en": "Lost contact; result unknown.", "he": "הקשר אבד. התוצאה לא ידועה."},
    "thread_unknown": {"en": "Task unavailable; result unknown.", "he": "המשימה אינה זמינה. התוצאה לא ידועה."},
    "thread_empty": {"en": "The task ended without a reply.", "he": "המשימה הסתיימה ללא תשובה."},
    "thread_task": {"en": "Background task", "he": "משימה ברקע"},
    "thread_unavailable": {"en": "This thread is unavailable. Return to the main chat.",
                           "he": "השרשור אינו זמין. יש לחזור לשיחה הראשית."},
    "status_state_running": {"en": "Running", "he": "פועל"},
    "status_state_queued": {"en": "Queued", "he": "בתור"},
    "status_state_completed": {"en": "Done", "he": "הושלם"},
    "status_state_failed": {"en": "Failed", "he": "נכשל"},
    "status_state_scheduled": {"en": "Scheduled", "he": "מתוזמן"},
    "status_state_stopped": {"en": "Stopped", "he": "נעצר"},
    "status_automation": {"en": "Automation", "he": "אוטומציה"},
    "status_command": {"en": "Command", "he": "פקודה"},
    "status_background": {"en": "Background", "he": "ברקע"},
    "status_stale": {"en": "This section is out of date: open the dialog again to update it.", "he": "הנתונים אינם עדכניים. יש לפתוח את החלון מחדש."},
    "status_schedule_unavailable": {"en": "Scheduled automations are unavailable on this Gateway.", "he": "משימות מתוזמנות לא זמינות בשער הזה."},
    "status_next": {"en": "Next ", "he": "הפעלה הבאה: "},
    "status_by": {"en": "by ", "he": "על ידי "},
    "status_now": {"en": "now", "he": "עכשיו"},
    "status_in": {"en": "in ", "he": "בעוד "},
    "status_last_failed": {"en": "Last run failed", "he": "ההרצה האחרונה נכשלה"},
    "status_failure_count": {"en": "Failed {n} times in a row", "he": "נכשל {n} פעמים ברצף"},
    "status_scheduled": {"en": "Scheduled", "he": "משימות מתוזמנות"},
    "status_subagents": {"en": "Subagents", "he": "עוזרים"},
    "status_state_cancelled": {"en": "Cancelled", "he": "בוטל"},
    "status_state_timed_out": {"en": "Timed out", "he": "תם הזמן"},
    "status_state_ended": {"en": "Ended", "he": "הסתיים"},
    "status_state_skipped": {"en": "Skipped", "he": "דולג"},
    "status_state_cut_off": {"en": "Cut off", "he": "נקטע"},
    "status_state_done": {"en": "Done", "he": "הושלם"},
    "status_state_returned": {"en": "Returned", "he": "החזיר תשובה"},
    "status_state_launched": {"en": "Background", "he": "ברקע"},
    "status_agents_recent": {"en": "Claude Code Agent calls in this chat's last {n} messages, as their tool cards show them.", "he": "קריאות לעוזרי Claude Code ב־{n} ההודעות האחרונות, לפי כרטיסי הכלים."},
    "status_agents_none_recent": {"en": "No Claude Code Agent calls in this chat's last {n} messages.", "he": "לא נמצאו קריאות לעוזרי Claude Code ב־{n} ההודעות האחרונות."},
    "status_agents_note": {"en": "Claude Code Agent calls in this chat, as their tool cards show them.", "he": "קריאות לעוזרי Claude Code בשיחה זו, לפי כרטיסי הכלים."},
    "status_agents": {"en": "In-process agents", "he": "עוזרים פנימיים"},
    "status_bg_empty": {"en": "Nothing in the background for this chat.", "he": "אין משימות ברקע בשיחה הזו."},
    "status_scheduled_empty": {"en": "Nothing scheduled for this chat.", "he": "אין משימות מתוזמנות בשיחה הזו."},
    "status_children_empty": {"en": "No sub-agents in this chat.", "he": "אין עוזרים בשיחה הזו."},
    "status_agents_empty": {"en": "No Claude Code Agent calls in this chat.", "he": "אין פעולות של עוזרי Claude Code בשיחה הזו."},
    "status_waiting": {"en": "Still waiting for subagents.", "he": "עדיין מחכה לעוזרים."},
    "status_fetch_failed": {"en": "Failed to fetch", "he": "הבקשה נכשלה"},
    "status_children_error": {"en": "Could not load the sub-agents.", "he": "לא הצלחתי לטעון את העוזרים."},
    "status_compact": {"en": "Compact", "he": "צמצום ההקשר"},
    "status_compacting": {"en": "Compacting…", "he": "מצמצם…"},
    "status_close": {"en": "Close", "he": "סגירה"},
    "status_retry": {"en": "Retry", "he": "ניסיון נוסף"},
    "status_loading_status": {"en": "Loading status", "he": "טוען מצב"},
    "status_week": {"en": "Week", "he": "שבוע"},
    "status_five_hours": {"en": "5h", "he": "5 שעות"},
    "status_context": {"en": "Context", "he": "הקשר"},
    "status_no_context": {"en": "No context data", "he": "אין נתוני הקשר"},
    "status_loading": {"en": "Loading…", "he": "טוען…"},
    "status_limits": {"en": "Rate limits", "he": "מגבלות שימוש"},
    "status_provider": {"en": "This session has no provider yet.", "he": "עדיין אין ספק לשיחה הזו."},
    "status_used": {"en": "used", "he": "בשימוש"},
    "status_reset": {"en": "resets in ", "he": "איפוס בעוד "},
    "status_response": {"en": "No rate-limit data available right now (a response is in progress).", "he": "אין כרגע נתוני מגבלות שימוש (תשובה נכתבת)."},
    "status_no_limits": {"en": "No rate-limit data available right now.", "he": "אין כרגע נתוני מגבלות שימוש."},
    "status_unavailable": {"en": "Unavailable", "he": "לא זמין"},
    "status_error": {"en": "Error", "he": "שגיאה"},
    "status_tasks_error": {"en": "Background commands and media jobs are not available on this Gateway.", "he": "משימות הרקע לא זמינות"},
    "status_thinking": {"en": "Thinking level", "he": "רמת חשיבה"},
    "status_default": {"en": "Model default (inherit)", "he": "ברירת המחדל של המודל"},
    "status_saving": {"en": "Saving...", "he": "שומר…"},
    "status_open": {"en": "Open in OpenClaw ↗", "he": "פתיחה ב־OpenClaw ↗"},
    "status_refresh": {"en": "Refresh", "he": "רענון"},
    "status_details": {"en": "Agent details", "he": "פרטי העוזר"},
    "status_back": {"en": "Back", "he": "חזרה"},
    "status_from": {"en": "from", "he": "מתוך"},
    "status_from_standalone": {"en": "From", "he": "מתוך"},
    "status_task": {"en": "Task", "he": "משימה"},
    "status_task_error": {"en": "Could not load task details.", "he": "לא הצלחתי לטעון את פרטי המשימה."},
    "status_less": {"en": "Show less", "he": "הצג פחות"},
    "status_more": {"en": "Show more", "he": "הצג עוד"},
    "status_gone": {
        "en": 'Its session was removed when it ended (spawned with cleanup "delete"), so its run is no longer kept.',
        "he": "השיחה של העוזר נמחקה אוטומטית בסיום העבודה, ולכן אין עוד תיעוד של השלבים.",
    },
    "status_cli_running": {"en": "Working… tool calls appear when this run ends", "he": "עובד… הפעלות הכלים יופיעו בסיום העבודה"},
    "status_cli_stopped": {"en": "Stopped: its tool calls were not saved. A claude-cli run saves them when it ends.", "he": "נעצר: הפעלות הכלים לא נשמרו. הן נשמרות רק בסיום העבודה."},
    "status_working_step": {"en": "Working… (step {n})", "he": "עובד… (שלב {n})"},
    "status_excluded": {"en": "{n} earlier steps not shown", "he": "{n} שלבים קודמים לא מוצגים"},
    "status_earlier": {"en": "Show earlier steps", "he": "הצג שלבים קודמים"},
    "status_copy_code": {"en": "Copy code", "he": "העתקת קוד"},
    "status_copied": {"en": "Copied", "he": "הועתק"},
    "status_copy_failed": {"en": "Copy failed", "he": "ההעתקה נכשלה"},
    "status_truncated": {"en": "Truncated", "he": "הטקסט קוצר"},
    "status_output": {"en": "Output", "he": "פלט"},
    "status_result": {"en": "No result.", "he": "אין תוצאה."},
    "status_messages": {"en": "No messages.", "he": "אין הודעות."},
    "status_tokens": {"en": "tokens", "he": "יחידות טקסט"},
    "status_updated": {"en": "Updated ", "he": "עודכן בשעה "},
    "status_via": {"en": "via ", "he": "דרך "},
    "status_user": {"en": "You", "he": "אתם"},
    "status_saved": {"en": "Saved: ", "he": "נשמר: "},
    "status_model": {"en": "Model default", "he": "ברירת המחדל של המודל"},
    "status_save_error": {"en": "Could not save: ", "he": "לא הצלחתי לשמור: "},
    "status_changed": {"en": "Status changed. Reload the page.", "he": "חלון המצב השתנה. יש לרענן את הדף."},
    "status_chat_model": {"en": "this chat's model", "he": "המודל של השיחה"},
    "status_ladder_advertised": {"en": "The levels are the ones the Gateway offers for {model}.", "he": "אלו רמות החשיבה הזמינות עבור {model}."},
    "status_ladder_empty": {"en": "The Gateway offers no thinking levels for {model}.", "he": "אין רמות חשיבה זמינות עבור {model}."},
    "status_ladder_unknown": {"en": "The Gateway lists no thinking levels for {model}.", "he": "לא צוינו רמות חשיבה עבור {model}."},
    "status_ladder_unavailable": {"en": "Could not read the thinking levels from the Gateway; only Model default can be saved now.", "he": "לא הצלחתי לבדוק אילו רמות חשיבה זמינות. כרגע אפשר לשמור רק את ברירת המחדל של המודל."},
    "status_not_offered": {"en": " (not offered by {model})", "he": " (לא זמין עבור {model})"},
    "status_unchecked": {"en": " (saved, not checked)", "he": " (נשמר, לא נבדק)"},
    "status_thinking_note": {"en": "Your default for chats that set no level in Advanced Params (Reasoning Effort). Model default sends no level, so the model uses its own.", "he": "ברירת המחדל לשיחות שלא הוגדרה בהן רמת חשיבה בהגדרות המתקדמות. בחירה בברירת המחדל של המודל משאירה את ההחלטה למודל."},
    "status_retained_known": {"en": "Your saved level {level} is kept, but {model} does not offer it, so it uses its own level.", "he": "הרמה {level} נשמרה, אך אינה זמינה עבור {model}. המודל ישתמש בברירת המחדל שלו."},
    "status_retained_unknown": {"en": "Your saved level {level} is kept; the Gateway decides at send time.", "he": "הרמה {level} נשמרה. הרמה תיקבע בזמן השליחה."},
    "status_slow": {"en": "Status is taking longer than expected.", "he": "טעינת חלון המצב נמשכת יותר מהצפוי."},
    "status_no_message": {"en": "This chat has no OpenClaw message yet", "he": "עדיין אין בשיחה הזו הודעה של OpenClaw"},
    "status_not_saved": {"en": "Not saved", "he": "לא נשמר"},
    "status_reload": {"en": "Could not load Status. Reload the page.", "he": "לא הצלחתי לטעון את חלון המצב. יש לרענן את הדף."},
    # Status lines.
    "thinking": {"en": "Thinking...", "he": "חושב…"},
    "queued_behind": {"en": "Waiting -- your message is queued behind an active response...",
                      "he": "ממתין: ההודעה בתור…"},
    "queued_wait": {"en": "Queued: waiting for the current run to finish…",
                    "he": "בתור: מחכה שהמשימה הנוכחית תסתיים…"},
    "continuing": {"en": "Continuing the current task; your message is next…",
                   "he": "מסיים משימה קודמת, ההודעה שלך הבאה…"},
    "queue_save_failed": {"en": "Delivered. Reply save failed.",
                          "he": "נמסר. שמירת התשובה נכשלה."},
    "queue_unconfirmed": {"en": "Unconfirmed. Check chat before resending.",
                          "he": "לא אושר. בדקו בשיחה לפני שליחה חוזרת."},
    "steer_pending": {"en": "Sent while the agent works: it reads it at its next step…",
                      "he": "נשלח תוך כדי עבודה, ייקרא בצעד הבא…"},
    "sending_message": {"en": "Sending your message…", "he": "שולח את ההודעה שלך…"},
    "sending_answer": {"en": "Sending answer...", "he": "שולח את התשובה שלך…"},
    "answer_sent": {"en": "Answer sent; continuing...", "he": "התשובה נשלחה, ממשיך…"},
    "stopped": {"en": "Stopped", "he": "נעצר"},
    "gateway_wait": {"en": "Waiting for the gateway…", "he": "אין חיבור כרגע, ממתין…"},
    "background_agents_one": {"en": "Waiting on 1 background agent", "he": "מחכה לעוזר שעובד ברקע"},
    "background_agents": {"en": "Waiting on {n} background agents", "he": "מחכה ל-{n} עוזרים שעובדים ברקע"},
    # Notes in a reply's text.
    "stopped_reason": {"en": "**Stopped.**", "he": "**נעצר.**"},
    "no_reply_text": {"en": "_(This turn produced no reply text.)_", "he": "_(אין תשובה בכתב הפעם.)_"},
    "sent_with_next": {"en": "_(This message was sent together with your next one: "
                             "the answer is in the next reply.)_",
                       "he": "_(ההודעה נשלחה יחד עם ההודעה הבאה שלך: התשובה בהודעה הבאה.)_"},
    "not_sent": {"en": "_(Stopped: this message was not sent to the agent.)_",
                 "he": "_(נעצר: ההודעה לא נשלחה.)_"},
    "send_failed": {"en": "_(This message was to go together with your next one, "
                          "which could not be sent: see the next reply.)_",
                    "he": "_(ההודעה הייתה אמורה להישלח יחד עם הבאה, שלא נשלחה: ראו בתשובה הבאה.)_"},
    # What a run that yielded without a word or an acknowledgment ends with.
    "yield_wait": {"en": "_(Waiting for the sub-agents: their answer comes in the next reply.)_",
                   "he": "_(מחכה לעוזרים שעובדים ברקע: התשובה שלהם תגיע בהודעה הבאה.)_"},
    "steered_into_running": {"en": "_(Sent to the reply that was already running: the agent answers it there.)_",
                             "he": "_(נוספה לתשובה שכבר הייתה בדרך: התשובה שם.)_"},
    "image_not_relayed": {"en": "_(Note: that image couldn't be relayed to the agent -- "
                                "only the text below was sent.)_",
                          "he": "_(שימו לב: לא הצלחתי לקבל את התמונה, נשלח רק הטקסט.)_"},
    "response_failed": {"en": "**The response failed.** Please try again.",
                        "he": "**התשובה נכשלה.** כדאי לנסות שוב."},
    "response_timed_out": {"en": "**The response timed out.** Please try again.",
                           "he": "**התשובה לקחה יותר מדי זמן.** כדאי לנסות שוב."},
    "pending_sent": {"en": "_(Sent at {when}, while the gateway was down. Delivered now.)_",
                     "he": "_(נשלחה ב-{when}, כשלא היה חיבור. נמסרה עכשיו.)_"},
    "pending_no_sender": {"en": "**Not sent.** This message waited for the connection, and it is no longer known "
                                "who wrote it. Please send it again.",
                          "he": "**לא נשלחה.** ההודעה חיכתה לחיבור, וכבר לא ידוע מי כתב אותה. אפשר לשלוח שוב."},
    "pending_no_chat_access": {"en": "**Not sent.** This message waited for the connection, and whoever wrote it can "
                                     "no longer write in this chat.",
                               "he": "**לא נשלחה.** ההודעה חיכתה לחיבור, ומי שכתב אותה כבר לא יכול לכתוב בשיחה הזו."},
    "pending_no_model": {"en": "**Not sent.** This message waited for the connection, and its model is no longer "
                               "available to you. Please choose another model and send it again.",
                         "he": "**לא נשלחה.** ההודעה חיכתה לחיבור, והמודל שלה כבר לא זמין לך. אפשר לבחור מודל אחר ולשלוח שוב."},
    "held_not_sent": {"en": "**Not sent.** This message waited for the reply before it and could not be sent on: its "
                            "model may not be available to you. Please choose another model and send it again.",
                      "he": "**לא נשלחה.** ההודעה חיכתה לתשובה שלפניה ולא נשלחה הלאה: אולי המודל שלה לא זמין לך. "
                            "אפשר לבחור מודל אחר ולשלוח שוב."},
    "gateway_lost_run": {"en": "_(The Gateway restarted while this reply was running and did not continue it.)_",
                         "he": "_(המערכת הופעלה מחדש באמצע התשובה, והתשובה לא הושלמה. אפשר לשלוח שוב.)_"},
    "limit_parked": {"en": "_(Out of model budget until {when}. I'll continue on my own then.)_",
                     "he": "_(נגמר התקציב עד {when}, אמשיך לבד.)_"},
    "limit_parked_unknown": {"en": "_(Out of model budget for now. I'll try again on my own within the hour.)_",
                             "he": "_(נגמר התקציב כרגע, אנסה שוב לבד בתוך שעה.)_"},
    "turn_cut_off": {"en": "_(This reply was cut off: the run was interrupted again after "
                           "{tries} attempts to continue it.)_",
                     "he": "_(התשובה נקטעה ולא הצלחתי להשלים אותה. אפשר לשלוח שוב.)_"},
    "orphan_stub": {"en": "*This reply was cut off before it finished (Open WebUI restarted or "
                          "lost the run), and no reply for it could be recovered from OpenClaw. "
                          "Send the message again if you still need an answer.*",
                    "he": "*התשובה נקטעה לפני שהסתיימה ולא הצלחתי לשחזר אותה. "
                          "אפשר לשלוח את ההודעה שוב.*"},
    "orphan_stub_silent": {"en": "*The run for this message stopped without leaving a reply in the transcript.*",
                           "he": "*הטיפול בהודעה הזו נעצר בלי תשובה.*"},
    "compacting": {"en": "🧹 _Compacting context…_", "he": "🧹 _מסכם את השיחה כדי לפנות מקום…_"},
    "compaction_failed": {"en": "🧹 _Context compaction did not complete: the conversation goes on uncompacted._",
                          "he": "🧹 _הסיכום לא הושלם, השיחה ממשיכה כרגיל._"},
    "compaction_skipped": {"en": "🧹 _Context compaction skipped: nothing to compact yet._",
                           "he": "🧹 _אין עדיין מה לסכם._"},
    "compaction_stopped": {"en": "🧹 _Context compaction stopped._", "he": "🧹 _הסיכום נעצר._"},
    "compacted_summary": {"en": "🧹 Context compacted", "he": "🧹 השיחה סוכמה"},
    "compacted_was": {"en": " · was ~{tokens} tokens", "he": ""},
    "compacted_body": {"en": "Older messages in this conversation were summarized to free up the model's "
                             "context. The agent continues from that summary plus the most recent messages; "
                             "everything stays visible here.",
                       "he": "הודעות ישנות בשיחה סוכמו כדי לפנות מקום. ההמשך מתבסס על הסיכום ועל "
                             "ההודעות האחרונות, והכול עדיין מופיע כאן."},
    # The Pipe's own card label.
    "subagent_card": {"en": "Sub-agent", "he": "עוזר"},
    # A tool card's header (Open WebUI's `display_labels`): running, then done. English keeps the
    # tool's own name, plus the title the agent gave the call; Hebrew says what it does.
    "tool_command_running": {"en": "{name}{title}", "he": "מריץ פקודה"},
    "tool_command": {"en": "{name}{title}", "he": "הריץ פקודה"},
    "tool_read_running": {"en": "{name}{title}", "he": "קורא"},
    "tool_read": {"en": "{name}{title}", "he": "קרא"},
    "tool_edit_running": {"en": "{name}{title}", "he": "כותב לקובץ"},
    "tool_edit": {"en": "{name}{title}", "he": "כתב לקובץ"},
    "tool_search_running": {"en": "{name}{title}", "he": "מחפש ברשת"},
    "tool_search": {"en": "{name}{title}", "he": "חיפש ברשת"},
    "tool_fetch_running": {"en": "{name}{title}", "he": "פותח דף"},
    "tool_fetch": {"en": "{name}{title}", "he": "פתח דף"},
    "tool_helper_running": {"en": "{name}{title}", "he": "מפעיל עוזר"},
    "tool_helper": {"en": "{name}{title}", "he": "הפעיל עוזר"},
    "tool_lookup_running": {"en": "{name}{title}", "he": "מחפש"},
    "tool_lookup": {"en": "{name}{title}", "he": "חיפש"},
    "tool_tools_running": {"en": "{name}{title}", "he": "מחפש כלי"},
    "tool_tools": {"en": "{name}{title}", "he": "מצא כלי"},
    "tool_tool_running": {"en": "{name}{title}", "he": "משתמש בכלי"},
    "tool_tool": {"en": "{name}{title}", "he": "השתמש בכלי"},
}

# The last UI language each Open WebUI user sent: for replies written without a request.
_UI_LANG_BY_USER: dict[str, str] = {}


def ui_lang(metadata) -> str:
    """`he` or `en`: the UI language of a request's metadata (`{{USER_LANGUAGE}}`)."""
    variables = (metadata or {}).get("variables") if isinstance(metadata, dict) else None
    lang = (variables or {}).get(UI_LANG_VAR) if isinstance(variables, dict) else None
    code = str(lang or "").split("-", 1)[0].lower()
    return code if code in (UI_LANG_DEFAULT, UI_LANG_HEBREW) else UI_LANG_DEFAULT


def ui_lang_remember(user_id, metadata) -> str:
    """The request's language, kept as this user's for replies written later without one."""
    lang = ui_lang(metadata)
    if user_id:
        _UI_LANG_BY_USER[user_id] = lang
    return lang


def ui_lang_of(user_id) -> str:
    """The language of `user_id`'s last request since this process started, else English."""
    return _UI_LANG_BY_USER.get(user_id or "", UI_LANG_DEFAULT)


def ui_text(key: str, lang: str = UI_LANG_DEFAULT, **values) -> str:
    """Line `key` of UI_TEXT in `lang` (English when the table has no `lang` for it), formatted
    with `values`. An empty line is a line: a part with nothing to say in that language."""
    entry = UI_TEXT[key]
    text = entry[lang] if lang in entry else entry[UI_LANG_DEFAULT]
    return text.format(**values) if values else text


def ui_texts(key: str, **values) -> tuple[str, ...]:
    """Line `key` in every language: to recognise it in a saved reply whatever its language."""
    return tuple(text.format(**values) if values else text for text in UI_TEXT[key].values())
