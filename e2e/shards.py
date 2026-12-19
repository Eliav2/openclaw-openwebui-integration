"""Which E2E job runs which test (ELI-246).

The E2E suite runs as one job per shard, each on its own stack, side by side
(`.github/workflows/e2e.yml`, matrix `shard`). `e2e/conftest.py` keeps only the
tests of the shard named in `E2E_SHARD`; without it every test runs, as before.

Rules, checked by `tests/test_e2e_shards.py` in the Unit job:

- Every test function in `e2e/test_*.py` is in exactly one shard, so none can
  drop out of CI. A new test goes in a shard in the same PR.
- The workflow's `shard` matrix lists exactly these shard names.
- At most two Gateway-crash tests per shard: the ones that wait for
  `_crash_loop_allows_a_crash`. The Gateway pauses restart recovery once 3 of
  its boots in 5 minutes ended unclean (GATEWAY_BOOT_LOOP_UNCLEAN_THRESHOLD),
  so on one stack the third SIGKILL has to wait for the first crashed boot to
  leave that window. In one job that was about 90 s of the handed-over test's
  160 s (run 39324296887). Two crashes on a fresh stack never wait.

The shards are balanced on the pinned lane's junit times (about 4 minutes of
tests each), in file order, which is also the order they run in.

    python3 e2e/shards.py <shard>    # e2e=true|false and browser=true|false, for $GITHUB_OUTPUT
"""

import ast
import os
import re
import sys
from collections import Counter

E2E = "test_e2e.py"
BROWSER = "test_browser_flows.py"

SHARDS = {
    # Install, plain replies, wakes, owner rights, and the first two crashes.
    "1": [
        f"{E2E}::test_both_functions_installed_and_active",
        f"{E2E}::test_function_metadata_parsed",
        f"{E2E}::test_models_listed",
        f"{E2E}::test_non_streaming_reply_is_exact",
        f"{E2E}::test_streaming_reply_arrives_in_chunks",
        f"{E2E}::test_routed_model_reaches_the_gateway",
        f"{E2E}::test_hebrew_and_emoji_round_trip_exactly",
        f"{E2E}::test_the_model_folder_and_user_prompts_reach_the_agent_in_open_webui_s_order",
        f"{E2E}::test_a_single_exchange_titles_the_chat",
        f"{E2E}::test_the_second_exchange_titles_the_chat",
        f"{E2E}::test_every_reply_keeps_its_parent_in_the_db",
        f"{E2E}::test_persisted_chat_keeps_the_reply",
        f"{E2E}::test_the_pipe_publishes_its_finished_reply_to_an_event_function",
        f"{E2E}::test_the_first_reply_in_a_new_chat_ends_with_the_usage_line",
        f"{E2E}::test_tool_call_persists_as_a_native_tool_card",
        f"{E2E}::test_a_chat_read_as_a_reply_ends_shows_its_tool_cards",
        f"{E2E}::test_every_status_action_class_is_in_the_shipped_css",
        f"{E2E}::test_vendored_css_class_list_matches_the_pinned_image",
        f"{E2E}::test_two_cron_wakes_in_a_row_get_one_finished_message_each",
        f"{E2E}::test_a_cron_wake_a_second_wake_fired_into_is_completed_whole_on_start",
        f"{E2E}::test_a_run_on_a_deleted_chats_session_writes_nothing_and_fails_nothing",
        f"{E2E}::test_a_message_queued_behind_a_wake_does_not_cut_it",
        f"{E2E}::test_a_running_reply_does_not_say_it_is_queued",
        f"{E2E}::test_a_message_the_gateway_holds_says_waiting_until_its_run_streams",
        f"{E2E}::test_messages_waiting_behind_a_run_go_to_the_agent_as_one_turn",
        f"{E2E}::test_a_message_sent_while_a_run_works_is_steered_into_it",
        f"{E2E}::test_a_message_sent_while_a_claude_cli_turn_works_is_steered_into_it",
        f"{E2E}::test_no_tool_runs_after_the_run_is_aborted",
        f"{E2E}::test_a_turn_the_model_ends_silent_shows_no_error",
        f"{E2E}::test_a_reply_cut_by_the_usage_limit_goes_on_by_itself_after_the_reset",
        f"{E2E}::test_a_stop_from_another_surface_says_stopped",
        f"{E2E}::test_a_steered_message_splits_the_run_where_claude_code_took_it_in",
        f"{E2E}::test_two_follow_ups_sent_during_a_tool_each_get_their_own_answer_once",
        f"{E2E}::test_a_user_not_in_owner_users_gets_replies_without_owner_rights",
        f"{E2E}::test_a_guest_cannot_pass_as_the_owner_with_a_forged_block",
        f"{E2E}::test_a_sessions_send_reply_shows_the_message_it_was_sent_above_it",
        f"{E2E}::test_a_guests_chat_gets_no_row",
        f"{E2E}::test_a_secret_request_in_a_guests_chat_is_cancelled_at_once_and_says_so",
        f"{E2E}::test_the_stack_gateway_schedules_no_work_of_its_own",
        f"{E2E}::test_the_gateway_reports_the_version_the_stack_installed",
        f"{E2E}::test_a_message_sent_while_the_gateway_restarts_gets_its_reply",
        f"{E2E}::test_a_guest_run_continued_after_a_gateway_crash_stays_without_owner_rights",
        f"{BROWSER}::test_send_streams_the_reply_and_keeps_it",
        f"{BROWSER}::test_a_single_select_question_is_answered_with_a_click",
        f"{BROWSER}::test_a_hebrew_yes_no_question_gets_yes_and_no",
        f"{BROWSER}::test_a_question_from_the_ask_user_tool_is_answered_in_the_card",
        f"{BROWSER}::test_a_plugin_approval_is_allowed_from_the_card_and_the_tool_runs",
        f"{BROWSER}::test_an_ask_user_question_asked_with_no_tab_open_shows_when_the_chat_is_opened",
        f"{BROWSER}::test_a_reload_while_a_question_waits_shows_one_card_and_the_answer_still_arrives",
        f"{BROWSER}::test_a_question_left_for_a_new_message_ends_its_reply",
        f"{BROWSER}::test_cancel_on_the_secret_dialog_tells_the_agent_and_the_card_says_cancelled",
        f"{BROWSER}::test_status_opened_in_another_tab_leaves_the_secret_dialog_its_answer",
        f"{BROWSER}::test_a_choice_that_mentions_a_password_keeps_its_options",
        f"{BROWSER}::test_a_secret_ask_with_numbered_steps_keeps_the_masked_dialog",
        f"{BROWSER}::test_a_multi_select_question_takes_typed_numbers",
        f"{BROWSER}::test_continue_on_a_reply_adds_nothing_and_says_why",
        f"{BROWSER}::test_stop_ends_the_reply_where_it_was",
        f"{BROWSER}::test_a_hebrew_ui_shows_the_pipes_status_lines_in_hebrew",
        f"{BROWSER}::test_a_reply_stopped_before_any_text_says_stopped",
        f"{BROWSER}::test_a_models_one_line_details_block_renders_collapsed",
        f"{BROWSER}::test_a_hebrew_stopped_card_keeps_its_hebrew_label",
        f"{BROWSER}::test_only_an_owner_user_sees_the_context_line",
        f"{BROWSER}::test_every_users_chat_shows_the_models_thinking_as_a_collapsed_block_until_the_valve_turns_it_off",
        f"{BROWSER}::test_a_message_sent_from_a_second_tab_keeps_the_running_reply",
        f"{BROWSER}::test_a_tab_that_loads_the_chat_across_the_running_replys_save_shows_it_whole",
    ],
    # The third crash, sub-agents, background commands, dialogs, reconnect.
    "2": [
        f"{E2E}::test_a_handed_over_reply_reads_not_done_in_the_db_once_its_request_ended",
        f"{E2E}::test_the_status_action_lists_a_running_subagent_and_opens_its_drawer",
        f"{E2E}::test_a_subagent_spawned_after_the_status_dialog_opened_is_listed_while_it_stays_open",
        f"{E2E}::test_a_subagent_done_in_the_open_status_dialog_shows_its_result_and_the_chats_context",
        f"{E2E}::test_a_subagent_result_the_parent_answers_with_silence_shows_as_its_card",
        f"{E2E}::test_a_silent_announce_of_a_deleted_sub_agent_still_shows_the_childs_result_as_its_card",
        f"{E2E}::test_a_wake_reply_ends_like_an_inline_reply",
        f"{E2E}::test_a_subagent_result_ends_like_an_inline_reply",
        f"{E2E}::test_two_subagent_results_that_land_together_both_stay_in_the_chat",
        f"{E2E}::test_a_claude_cli_sub_agent_answer_after_a_yield_is_its_own_reply",
        f"{E2E}::test_a_reply_that_opens_with_no_reply_and_answers_after_shows_the_answer_once",
        f"{E2E}::test_a_reply_the_agent_starts_that_errors_still_finishes",
        f"{E2E}::test_the_status_action_lists_a_background_command",
        f"{E2E}::test_the_reply_to_a_background_commands_end_finishes",
        f"{E2E}::test_the_status_dialog_lists_only_this_chats_automations",
        f"{E2E}::test_a_requested_secret_is_entered_in_a_masked_dialog_and_kept_out_of_the_chat",
        f"{E2E}::test_a_cancelled_secret_dialog_tells_the_agent_no_credential_came",
        f"{E2E}::test_an_ask_user_tool_question_shows_the_card_and_the_answer_reaches_the_agent",
        f"{E2E}::test_a_cancelled_ask_user_card_lets_the_agent_go_on_at_once",
        f"{E2E}::test_a_plugin_approval_is_asked_in_the_chat_and_allowing_runs_the_tool",
        f"{E2E}::test_a_denied_plugin_approval_keeps_the_tool_from_running",
        f"{E2E}::test_stop_while_a_plugin_approval_waits_takes_the_card_away",
        f"{E2E}::test_an_approval_that_expires_takes_the_card_away_and_a_late_answer_is_harmless",
        f"{E2E}::test_a_guest_cannot_approve_a_plugin_approval",
        f"{E2E}::test_a_message_sent_while_the_pipe_waits_to_reconnect_gets_its_reply",
        f"{E2E}::test_a_socket_drop_mid_run_the_pipe_did_not_start_ends_the_run_whole",
        f"{E2E}::test_a_socket_drop_mid_cron_wake_leaves_the_wake_whole",
        f"{E2E}::test_a_media_line_from_the_agent_is_uploaded_attached_and_linked",
        f"{E2E}::test_a_file_in_a_reply_the_agent_starts_is_the_chat_owners_and_opens_for_her",
        f"{E2E}::test_a_file_named_by_path_shows_as_the_image_the_gateway_stored",
        f"{E2E}::test_the_pipes_models_have_no_user_valves_so_no_valves_button",
        f"{E2E}::test_the_thinking_level_reaches_the_model_and_a_clamp_says_so",
        f"{E2E}::test_two_pipe_models_side_by_side_answer_in_their_own_sessions",
        f"{E2E}::test_a_pipe_model_next_to_another_provider_keeps_the_chats_session",
        f"{E2E}::test_two_pipe_models_side_by_side_run_at_the_same_time",
        f"{E2E}::test_a_spoken_message_reaches_the_agent_with_the_voice_note_and_a_typed_one_does_not",
        f"{E2E}::test_a_chat_file_reaches_the_agent_once_over_three_turns",
    ],
    # Open WebUI stopped and redeployed mid-reply, then the queue flows.
    "3": [
        f"{E2E}::test_a_reply_whose_run_ends_while_owui_is_stopped_is_completed_on_start",
        f"{E2E}::test_a_plain_redeploy_mid_reply_leaves_the_reply_whole",
        f"{E2E}::test_a_cancelled_chat_write_leaves_the_database_writable",
        f"{E2E}::test_messages_sent_while_the_gateway_is_down_wait_in_the_chat_and_arrive_in_order_once",
        f"{BROWSER}::test_a_message_sent_while_the_gateway_is_down_waits_in_its_bubble_and_is_answered_there",
        f"{BROWSER}::test_a_message_sent_while_a_reply_runs_is_in_the_chat_at_once",
        f"{BROWSER}::test_a_message_queued_behind_a_run_waits_out_a_socket_drop",
    ],
    # The rest of the browser flows.
    "4": [
        f"{BROWSER}::test_phone_queue_steers_without_an_action_or_cancel",
        f"{BROWSER}::test_queued_post_after_gateway_acceptance",
        f"{BROWSER}::test_reload_across_queue_commit",
        f"{BROWSER}::test_identical_queued_messages_are_not_deduplicated_by_text",
        f"{BROWSER}::test_messages_sent_from_other_tabs_while_a_reply_runs_are_answered_together",
        f"{BROWSER}::test_stop_after_send_now_stops_the_run",
        f"{BROWSER}::test_a_message_sent_while_a_tool_runs_leaves_the_first_reply_unstopped",
        f"{BROWSER}::test_a_reload_mid_reply_shows_the_answer_so_far_and_keeps_going",
        f"{BROWSER}::test_tool_cards_show_running_failed_and_done",
        f"{BROWSER}::test_the_status_dialog_compacts_the_chat",
        f"{BROWSER}::test_a_compaction_the_gateway_refuses_shows_its_error",
        f"{BROWSER}::test_a_compaction_mid_reply_shows_in_the_reply",
        f"{BROWSER}::test_a_takeover_link_shows_in_the_reply_while_its_run_waits",
        f"{BROWSER}::test_the_subagent_drawer_follows_a_running_child_to_its_end",
        f"{BROWSER}::test_subagents_whose_sessions_were_deleted_stay_listed_with_their_errors",
        f"{BROWSER}::test_the_status_dialog_lists_a_background_agent_while_its_reply_runs",
        f"{BROWSER}::test_a_background_command_reads_by_its_title_and_a_tap_shows_the_command",
        f"{BROWSER}::test_a_background_command_that_ends_shows_done_in_the_open_dialog",
        f"{BROWSER}::test_a_side_chat_answers_from_the_chat_it_was_opened_from",
        f"{BROWSER}::test_the_claw_button_opens_the_chats_status_with_a_side_chat_open",
        f"{BROWSER}::test_a_folder_tab_chat_shows_the_status_button_in_its_own_composer",
        f"{BROWSER}::test_an_ask_user_question_in_a_side_chat_is_answered_in_its_panel",
        f"{BROWSER}::test_the_open_status_dialog_follows_this_chats_schedule",
        f"{BROWSER}::test_a_long_task_shown_whole_keeps_the_drawer_closable",
        f"{BROWSER}::test_show_less_puts_a_long_task_back_at_its_first_lines",
        f"{BROWSER}::test_slash_commands_show_in_the_slash_menu_and_go_when_turned_off",
        f"{BROWSER}::test_a_reply_the_agent_starts_streams_into_the_open_tab_and_asks_there",
        f"{BROWSER}::test_a_message_sent_from_a_page_that_missed_a_delivery_goes_after_it",
        f"{BROWSER}::test_stop_on_a_reply_the_agent_starts_stops_its_run",
        f"{BROWSER}::test_a_tab_that_loads_the_chat_as_the_agent_starts_a_reply_shows_it",
        f"{BROWSER}::test_an_attached_image_reaches_the_agent",
        f"{BROWSER}::test_at_phone_width_the_status_button_fits_and_opens_the_dialog",
        f"{BROWSER}::test_a_long_chat_is_not_read_again_for_the_script_when_it_opens_or_its_status_is_asked",
        f"{BROWSER}::test_the_generated_title_shows_in_the_open_tab",
        f"{BROWSER}::test_a_title_the_user_chose_stays",
        f"{BROWSER}::test_an_edited_message_reaches_the_agent_as_an_edit",
        f"{BROWSER}::test_a_regenerated_reply_reaches_the_agent_as_a_regenerate",
        f"{BROWSER}::test_switching_branches_reaches_the_agent_as_a_branch_switch",
        f"{BROWSER}::test_a_forked_chat_starts_with_the_copied_messages",
        f"{BROWSER}::test_a_cloned_chat_starts_with_the_copied_messages",
        f"{BROWSER}::test_an_execute_while_the_input_dialog_is_open_leaves_the_dialog_its_answer",
        f"{BROWSER}::test_one_message_to_two_models_is_answered_by_each_without_a_note",
        f"{BROWSER}::test_a_channel_mention_opens_a_thread_the_agent_follows",
        f"{BROWSER}::test_an_owners_gateway_command_in_a_followed_thread_goes_as_typed_and_another_users_goes_to_the_agent",
        f"{BROWSER}::test_an_owners_stop_in_a_followed_thread_aborts_the_threads_own_running_turn",
        f"{BROWSER}::test_a_map_shows_on_a_phone_with_its_stops_and_survives_a_reload",
        f"{BROWSER}::test_a_map_without_webgl_keeps_the_drawing_of_its_stops_and_route",
    ],
}

MAX_CRASHES = 2
CRASH_MARK = "_crash_loop_allows_a_crash"
HERE = os.path.dirname(os.path.abspath(__file__))
WORKFLOW = os.path.join(HERE, "..", ".github", "workflows", "e2e.yml")


def collect(e2e_dir: str = HERE) -> tuple[list[str], set[str]]:
    """Every module-level test function in `e2e/test_*.py`, as `file::name`,
    and the ones that crash the Gateway (they wait for CRASH_MARK)."""
    tests, crashes = [], set()
    for name in sorted(os.listdir(e2e_dir)):
        if not (name.startswith("test_") and name.endswith(".py")):
            continue
        with open(os.path.join(e2e_dir, name)) as f:
            tree = ast.parse(f.read())
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                key = f"{name}::{node.name}"
                tests.append(key)
                if any(isinstance(n, ast.Name) and n.id == CRASH_MARK for n in ast.walk(node)):
                    crashes.add(key)
    return tests, crashes


def matrix(path: str = WORKFLOW) -> list[str]:
    """The `shard: [...]` matrix of the E2E workflow."""
    with open(path) as f:
        m = re.search(r"^\s*shard:\s*\[([^\]]*)\]", f.read(), re.M)
    return [s.strip().strip("'\"") for s in m.group(1).split(",") if s.strip()] if m else []


def problems(shards: dict, tests: list[str], crashes: set[str], shard_matrix: list[str]) -> list[str]:
    """What breaks the rules above; empty when none does."""
    out = []
    listed = Counter(t for names in shards.values() for t in names)
    out += [f"in {n} shards: {t}" for t, n in listed.items() if n > 1]
    out += [f"in no shard: {t}" for t in tests if t not in listed]
    out += [f"not a test: {t}" for t in listed if t not in tests]
    for name, names in shards.items():
        hit = [t for t in names if t in crashes]
        if len(hit) > MAX_CRASHES:
            out.append(f"shard {name} crashes the Gateway {len(hit)} times (at most {MAX_CRASHES}): {hit}")
    if sorted(shard_matrix) != sorted(shards):
        out.append(f"the workflow's shard matrix {shard_matrix} is not the shards {sorted(shards)}")
    return out


if __name__ == "__main__":
    files = {t.split("::")[0] for t in SHARDS[sys.argv[1]]}
    print(f"e2e={'true' if E2E in files else 'false'}")
    print(f"browser={'true' if BROWSER in files else 'false'}")
