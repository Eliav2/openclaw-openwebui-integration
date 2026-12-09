// Fold Responses stream events the way an Open WebUI chat tab does while a
// reply streams (the vendored `applyResponseStreamEvent`), for the live-order
// tests (ELI-122), and Open WebUI's cancel event. Reads a JSON array
// of events on stdin, prints the output list the tab renders.
//   bun scripts/owui_live_fold.ts < events.json
import { applyResponseStreamEvent } from '../tests/fixtures/test_fixture_owui_structured_output.ts';

// Open WebUI's cancel of a reply: `chat:runs:cancel` from 0.14.0, `chat:tasks:cancel` before.
const CANCEL_EVENTS = new Set(['chat:runs:cancel', 'chat:tasks:cancel']);

const events = JSON.parse(await Bun.stdin.text());
let output = [];
for (const event of events) {
	// Open WebUI's cancel of a reply replaces the message's output with its
	// own copy when it carries one (Chat.svelte, the cancel event's handler:
	// `if (data?.output)`), and otherwise leaves it.
	if (CANCEL_EVENTS.has(event.type)) {
		output = event.data?.output || output;
	} else {
		output = applyResponseStreamEvent(output, event);
	}
}
process.stdout.write(JSON.stringify(output));
