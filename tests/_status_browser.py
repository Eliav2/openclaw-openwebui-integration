"""Run the distributed Status scripts in Chromium, including from async tests."""
from concurrent.futures import ThreadPoolExecutor

_executor = ThreadPoolExecutor(max_workers=1)
_browser = None
_driver = None


def _run(script, data, timezone, width, reduced_motion, act):
    global _browser, _driver
    if _browser is None:
        from playwright.sync_api import sync_playwright
        _driver = sync_playwright().start()
        _browser = _driver.chromium.launch()
    page = _browser.new_page(timezone_id=timezone, viewport={"width": width, "height": 844},
                             reduced_motion=reduced_motion)
    try:
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<!doctype html><body></body>"))
        page.goto("http://localhost/c/test")
        page.set_default_timeout(4000)
        seen = page.evaluate("""async input=>{
          let now=input.now??Date.now();
          const intervals=new Map();
          window.Date.now=()=>now;
          window.setInterval=(fn,ms)=>{intervals.set(fn,ms);return fn};
          window.clearInterval=id=>intervals.delete(id);
          const tick=async seconds=>{
            now+=seconds*1000;
            for(const [fn,ms] of intervals) if(ms===1000)fn();
            await Promise.resolve();
          };
          const unfold=async n=>{
            const btn=section(n)?.querySelector('button.fold[aria-expanded=false]');
            if(btn){btn.click();await drawn()}
          };
          // Ark's state machines settle over several microtasks: one task later all of them are done.
          const drawn=()=>new Promise(resolve=>later(resolve,0));
          const run = async js=>{new Function(js)(); await drawn()};
          const el=id=>document.getElementById(id);
          const section=n=>el('openclaw-status-section-'+n);
          const text=node=>node?.innerText.replace(/\\s+/g,' ').trim() ?? null;
          const pending=new Map(), later=window.setTimeout, cancel=window.clearTimeout;
          window.setTimeout=(fn,ms,...args)=>{
            if(ms!==12345 && !(ms===2000 && input.done))return later(fn,ms,...args);
            pending.set(fn,fn);return fn;
          };
          window.clearTimeout=id=>{if(!pending.delete(id))cancel(id)};
          const fetches=[];
          if (!input.cookie) localStorage.setItem('token','tok-1');
          window.fetch=async (url,init)=>{
            const auth=new Headers(init.headers).get('Authorization');
            fetches.push({url,body:JSON.parse(init.body),...(auth?{auth}:{})});
            if(input.answers?.length){
              const status=input.answers.shift();
              if(typeof status==='object')return Response.json(status);
              if(status==='reject')throw TypeError('Failed to fetch');
              return Response.json({}, {status});
            }
            if(input.offline)throw Error("network");
            if(input.hold || JSON.parse(init.body).mode==="compact") return new Promise(()=>{});
            return Response.json({status:'ok'});
          };
          if(input.open) await run(input.open);
          for(const js of (input.fills||[]).filter((_,i)=>!(input.steps||[]).some(step=>step.refill===i)))await run(js);
        """ + script + "}", data)
        return act(page) if act else seen
    finally:
        page.close()


def render(script, data, tz="UTC", width=1200, reduced_motion="no-preference", act=None):
    """What `script` returns; or, with `act`, what `act(page)` does after it with real keys and touches."""
    return _executor.submit(_run, script, data, tz, width, reduced_motion, act).result(timeout=30)


def shutdown():
    def close():
        if _browser:
            _browser.close()
            _driver.stop()
    _executor.submit(close).result()
    _executor.shutdown()
