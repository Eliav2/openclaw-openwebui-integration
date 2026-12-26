"""Everything that expands in the Claw window (sections, background commands, tool cards), in Chromium (ELI-724)."""
import json
import unittest

from _status_browser import render
from test_status_action_unit import FULL_IDENTITY, _render_modal_open_js

NOW = 1_783_790_100_000
RUNNING = {"id": "c1", "title": "Build the site", "status": "running", "command": "make site", "startedAt": NOW}
CHILD = {"id": "k1", "title": "Compare hosts", "status": "running", "childSessionKey": "k1", "startedAt": NOW}
CARD = {"id": "call-1", "kind": "tool", "name": "read", "args": "README.md", "result": "Forecast app"}

# `head(kind)` / `body(kind)`: what a tap goes to and what it shows, for each of the three users.
_JS = r"""
const session=()=>window.__openclawStatus.session;
const settle=()=>new Promise(r=>later(r,30));
// A mounted trigger can still be below the viewport during sheet entry.
const entered=()=>Promise.all([...document.querySelectorAll('.claw-drawer')]
 .flatMap(sheet=>sheet.getAnimations().map(animation=>animation.finished)));
const until=async(what,test)=>{
 for(let i=0;i<200;i++){if(test())return;await new Promise(r=>later(r,10))}
 throw Error('never: '+what);
};
const drawer=()=>document.querySelector('[data-testid=openclaw-drawer-root]');
const at={
 section:()=>section('background').querySelector('button.fold'),
 row:()=>section('background').querySelector('[data-openclaw-bg-row] :is(summary,button)'),
 card:()=>drawer().querySelector('[data-openclaw-card-button]'),
};
const shows={
 section:()=>section('background').querySelector('[data-openclaw-bg-row]'),
 row:()=>section('background').querySelector('[data-openclaw-command]'),
 card:()=>drawer().querySelector('[data-openclaw-card] pre'),
};
const visible=kind=>!!shows[kind]()?.checkVisibility();
const part=kind=>shows[kind]()?.closest('[data-scope=collapsible][data-part=content]');
// Every state the content was in, with its animation and what the trigger said then: read as the page
// changes, so a slow runner cannot miss a short animation.
const record=kind=>{
 const seen=[];
 new MutationObserver(()=>{
  const e=part(kind);
  if(!e)return;
  const now=[e.dataset.state??'rest',getComputedStyle(e).animationName,at[kind]().ariaExpanded].join(' ');
  if(!seen.includes(now))seen.push(now);
 }).observe(document.body,{subtree:true,childList:true,attributes:true,attributeFilter:['data-state','aria-expanded']});
 return seen;
};
session().fill('background',{rows:[input.command]});
if(input.kind==='card'){
 session().show(input.child);
 session().receive({task:input.child,childSessionKey:input.child.childSessionKey,items:[input.card]});
}
await settle();
"""


def page(js, *, locale="en-US", direction="ltr", act=None, **data):
    start = (f"localStorage.setItem('locale',{json.dumps(locale)});"
             f"document.documentElement.dir={json.dumps(direction)};" + _render_modal_open_js(FULL_IDENTITY))
    motion = data.pop("reduced_motion", "no-preference")
    return render(_JS + js, {"now": NOW, "open": start, "hold": True, "command": RUNNING, "child": CHILD, "card": CARD,
                             **data}, width=390, reduced_motion=motion, act=act)


KINDS = ("section", "row", "card")


class ChevronTests(unittest.TestCase):

    def test_no_section_draws_a_plus_or_a_minus(self):
        heads = page("return [...document.querySelectorAll('button.fold')].map(text)")
        self.assertEqual(len(heads), 4)
        for head in heads:
            self.assertNotRegex(head, "[+−]")

    def test_one_chevron_points_down_closed_and_up_open(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                seen = page(r"""
const chevron=()=>at[input.kind]().querySelector('svg[data-part=indicator]');
const turn=()=>{const m=new DOMMatrix(getComputedStyle(chevron()).transform);return Math.round(m.d)};
if(visible(input.kind))at[input.kind]().click();
await until('closed',()=>!visible(input.kind)&&turn()===1);
const count=at[input.kind]().querySelectorAll('svg').length, closed=turn(), hidden=chevron().ariaHidden;
at[input.kind]().click();
await until('turned',()=>turn()===-1);
return {count,closed,hidden,open:turn()};
""", kind=kind)
                self.assertEqual(seen, {"count": 1, "closed": 1, "hidden": "true", "open": -1})

    def test_the_chevron_ends_the_line_in_both_directions(self):
        """Hebrew, and an English window in a right-to-left page."""
        for locale, direction, end in (("en-US", "ltr", "right"), ("he-IL", "rtl", "left"), ("en-US", "rtl", "left")):
            for kind in KINDS:
                with self.subTest(locale=locale, page=direction, kind=kind):
                    self.assertEqual(page(r"""
const line=at[input.kind]().getBoundingClientRect();
const mark=at[input.kind]().querySelector('svg').getBoundingClientRect();
return mark.left-line.left < line.right-mark.right ? 'left' : 'right';
""", kind=kind, locale=locale, direction=direction), end)


class AnimationTests(unittest.TestCase):

    def test_opening_and_closing_animate_the_height(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                seen = page(r"""
const k=input.kind, tap=()=>at[k]().click();
if(visible(k)){tap();await until('closed',()=>!shows[k]())}
const seen=record(k);
tap();
await until('measured',()=>parseFloat(part(k)?.style.getPropertyValue('--height'))>0);
await until('at rest',()=>getComputedStyle(part(k)).animationName==='none'&&!part(k).dataset.state);
const free=Math.abs(part(k).getBoundingClientRect().height-part(k).scrollHeight)<1;
tap();
await until('gone',()=>!shows[k]());
return {open:seen.includes('open claw-expand true'),closing:seen.includes('closed claw-collapse false'),free};
""", kind=kind)
                self.assertEqual(seen, {"open": True, "closing": True, "free": True})

    def test_reduced_motion_opens_and_closes_without_one(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                seen = page(r"""
const k=input.kind, seen=record(k);
const chevron=getComputedStyle(at[k]().querySelector('svg')).transitionProperty;
for(let i=0;i<2;i++){
 const was=visible(k); at[k]().click();
 await until('toggled',()=>visible(k)!==was);
}
return {recorded:seen.length>0,names:[...new Set(seen.map(e=>e.split(' ')[1]))],chevron};
""", kind=kind, reduced_motion="reduce")
                self.assertEqual(seen, {"recorded": True, "names": ["none"], "chevron": "none"})


    def test_only_a_tap_animates(self):
        """The window opens calm: a section its first fill opens is simply open. New data moves nothing."""
        seen = page(r"""
const rows=[...Array(40)].map((_,i)=>({...input.command,id:'c'+i,title:'Command '+i,preview:'old'}));
const seen=record('section'), body=document.querySelector('.claw-body');
const turned=new Set();
document.addEventListener('transitionrun',e=>turned.add(e.target.getAttribute('class')),true);
session().fill('scheduled',{rows:[input.command]});
session().fill('background',{rows});
await settle();
const scheduled=section('scheduled').querySelector('[data-part=content]');
const first={open:scheduled.checkVisibility(),name:getComputedStyle(scheduled).animationName};
at.row().click();await until('at rest',()=>visible('row')&&!part('row').dataset.state);
body.scrollTop=300;const place=body.scrollTop;
seen.length=0;turned.clear();
session().fill('background',{rows:rows.map(r=>({...r,preview:'new'}))});await settle();
return {first,place:[place>0,body.scrollTop-place],open:visible('section')&&visible('row'),
 moved:seen.filter(e=>!e.includes(' none ')),turned:[...turned]};
""")
        self.assertEqual(seen, {"first": {"open": True, "name": "none"}, "place": [True, 0], "open": True,
                                "moved": [], "turned": []})

    def test_quick_taps_end_where_the_last_one_says(self):
        """A second tap while it still opens closes it, and a third one opens it again."""
        for kind in KINDS:
            for taps in (2, 3):
                with self.subTest(kind=kind, taps=taps):
                    seen = page(r"""
const k=input.kind;
if(visible(k)){at[k]().click();await until('closed',()=>!shows[k]())}
for(let i=0;i<input.taps;i++){at[k]().click();await new Promise(r=>later(r,40))}
const said=at[k]().ariaExpanded, open=input.taps%2===1;
await until('at rest',()=>open?part(k)&&!part(k).dataset.state:!shows[k]());
return {said,shown:visible(k),still:at[k]().ariaExpanded};
""", kind=kind, taps=taps)
                    want = taps % 2 == 1
                    self.assertEqual(seen, {"said": str(want).lower(), "shown": want, "still": str(want).lower()})


    def test_a_tap_mid_way_turns_around_from_the_height_it_has(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                seen = page(r"""
const k=input.kind, frame=()=>new Promise(requestAnimationFrame);
if(visible(k)){at[k]().click();await until('closed',()=>!shows[k]())}
const height=()=>part(k)?.getBoundingClientRect().height??0, jumps=[];
at[k]().click();
for(const open of [false,true]){
 await until('mid-way',()=>open?height()<full*0.9:height()>4);
 var full=full??part(k).scrollHeight;
 let last=height();
 at[k]().click();
 for(let i=0;i<4;i++){
  await frame();
  const now=height();
  if(open?now<last-1:now>last+1)jumps.push([open,last,now]);
  last=now;
 }
}
return jumps;
""", kind=kind)
                self.assertEqual(seen, [])


class TapTargetTests(unittest.TestCase):

    def test_the_whole_line_is_the_button_and_a_finger_fits(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                seen = page(r"""
await entered();
const button=at[input.kind]().getBoundingClientRect(), line=at[input.kind]().parentElement.getBoundingClientRect();
const hit=x=>at[input.kind]().contains(document.elementFromPoint(x,button.top+button.height/2));
return {whole:button.width===line.width,tall:button.height>=44,ends:[hit(button.left+2),hit(button.right-2)]};
""", kind=kind)
                self.assertEqual(seen, {"whole": True, "tall": True, "ends": [True, True]})

    def test_a_button_holds_phrasing_content_only(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.assertEqual(page("return [...at[input.kind]().querySelectorAll('div,p,section')].length",
                                      kind=kind), 0)

    def test_a_drag_that_starts_on_a_header_scrolls_and_does_not_toggle(self):
        """The sheet moves by its grabber only (Layer.svelte: draggable={false}); a header is part of the list."""
        now = """()=>({open:document.querySelector('#openclaw-status-section-background button.fold').ariaExpanded,
 scrolled:document.querySelector('.claw-body').scrollTop,
 sheet:document.querySelector('[data-testid=openclaw-status-modal-root]').getBoundingClientRect().top})"""

        def drag(browser_page):
            before = browser_page.evaluate(now)
            box = browser_page.locator("#openclaw-status-section-background button.fold").bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            cdp = browser_page.context.new_cdp_session(browser_page)
            cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True})
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
            for up in range(12, 156, 12):
                cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y - up}]})
            cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            browser_page.wait_for_function("() => document.querySelector('.claw-body').scrollTop > 0")
            return before, browser_page.evaluate(now)

        before, after = page("""
session().fill('background',{rows:[...Array(40)].map((_,i)=>({...input.command,id:'c'+i}))});await settle();await entered();
""", act=drag)
        self.assertEqual((before["open"], before["scrolled"]), ("true", 0))
        self.assertEqual(after["open"], "true")
        self.assertGreater(after["scrolled"], 0)
        self.assertEqual(after["sheet"], before["sheet"])


class SameBehaviourTests(unittest.TestCase):
    """What the hand-made versions did, and the primitive must keep."""

    def test_the_default_is_chosen_on_the_first_fill_only(self):
        seen = page(r"""
const open=()=>at.section().ariaExpanded, idle={...input.command,status:'done',endedAt:input.now};
const first=open();
session().fill('scheduled',{rows:[idle]});await settle();
const other=()=>section('scheduled').querySelector('button.fold').ariaExpanded, folded=other();
session().fill('scheduled',{rows:[input.command]});await settle();
return {first,folded,later:other()};
""")
        self.assertEqual(seen, {"first": "true", "folded": "false", "later": "false"})

    def test_a_finished_sub_agent_does_not_close_its_section(self):
        seen = page(r"""
const open=()=>[section('subagents').querySelector('button.fold').ariaExpanded,
 !!section('subagents').querySelector('[data-openclaw-row]')?.checkVisibility()];
session().fill('subagents',{rows:[input.child]});await settle();
const running=open();
session().fill('subagents',{rows:[{...input.child,status:'done',endedAt:input.now}]});await settle();
return {running,done:open()};
""")
        self.assertEqual(seen, {"running": ["true", True], "done": ["true", True]})

    def test_sub_agent_rows_are_asked_for_on_the_first_opening_only(self):
        seen = page(r"""
const asks=()=>fetches.filter(f=>f.body.mode==='subagent-rows').length;
const fold=()=>section('subagents').querySelector('button.fold');
session().fill('subagents',{rows:[{...input.child,status:'done'}],pending:true});await settle();
const folded=asks(), out=[];
for(let i=0;i<3;i++){fold().click();await settle();out.push(asks())}
return {folded,out};
""")
        self.assertEqual(seen, {"folded": 0, "out": [1, 1, 1]})

    def test_an_open_row_stays_open_when_new_data_comes_in(self):
        seen = page(r"""
at.row().click();await until('open',()=>visible('row'));
session().fill('background',{rows:[{id:'c0',title:'Another',status:'running',command:'ls'},
 {...input.command,status:'done',command:'make site again'}]});await settle();
return [...section('background').querySelectorAll('[data-openclaw-command]')].filter(e=>e.checkVisibility()).map(text);
""")
        self.assertEqual(seen, ["make site again"])

    def test_enter_and_space_toggle_it_and_the_focus_stays(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                def keys(browser_page):
                    states = [browser_page.evaluate("[__open(),__focused()]")]
                    for key in ("Enter", "Space"):
                        browser_page.keyboard.press(key)
                        browser_page.wait_for_function("was => __open() !== was", arg=states[-1][0])
                        states.append(browser_page.evaluate("[__open(),__focused()]"))
                    return states

                seen = page(r"""
at[input.kind]().focus();
window.__open=()=>visible(input.kind);
window.__focused=()=>document.activeElement===at[input.kind]();
""", kind=kind, act=keys)
                first = seen[0][0]
                self.assertEqual(seen, [[first, True], [not first, True], [first, True]])

    def test_a_screen_reader_gets_a_button_with_its_state_and_what_it_opens(self):
        """`closed ... false` above: the state changes with the tap, not when the closing animation is over."""
        for kind in KINDS:
            with self.subTest(kind=kind):
                seen = page(r"""
const k=input.kind, state=()=>at[k]().ariaExpanded;
if(visible(k)){at[k]().click();await until('closed',()=>!visible(k))}
const closed=state();
at[k]().click();await until('open',()=>visible(k));
const named=document.getElementById(at[k]().getAttribute('aria-controls'))?.contains(shows[k]());
return {tag:at[k]().tagName,closed,open:state(),named};
""", kind=kind)
                self.assertEqual(seen, {"tag": "BUTTON", "closed": "false", "open": "true", "named": True})


if __name__ == "__main__":
    unittest.main()


class CodeBlockTests(unittest.TestCase):
    def test_command_is_literal_ltr_and_copies_exactly(self):
        command = "  echo '<script> & `x`'\n\tprintf שלום  \n"
        result = page("""
if(!at.row())at.section().click();
await until('row',at.row);
at.row().click();
await until('command',shows.row);
const pre=shows.row();
const copy=pre.parentElement.querySelector('button');
if(!copy)return 'no copy';
let copied;
Object.defineProperty(navigator,'clipboard',{value:{writeText:async s=>{copied=s}}});
copy.click();
await settle();
return [pre.textContent,pre.querySelectorAll('script').length,getComputedStyle(pre).direction,
 getComputedStyle(pre).textAlign,copied,copy.textContent.trim(),at.row().title];
""", command={**RUNNING, "command": command}, locale="he", direction="rtl")
        self.assertEqual(result, [command, 0, "ltr", "left", command, "הועתק", ""])

    def test_tool_copy_refusal_and_cut_output(self):
        result = page("""
at.card().click();
await until('args',shows.card);
const card=shows.card().closest('[data-openclaw-card]');
const copy=card.querySelector('button[data-copy]');
if(!copy)return 'no copy';
Object.defineProperty(navigator,'clipboard',{value:{writeText:async()=>{throw Error('denied')}}});
copy.click();
await settle();
return [copy.textContent.trim(),card.querySelectorAll('button[data-copy]').length,
 card.textContent.includes('Truncated')];
""", kind="card", card={**CARD, "result": "…tail", "truncated": True})
        self.assertEqual(result, ["Copy failed", 2, True])
