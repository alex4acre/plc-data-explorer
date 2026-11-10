# SPDX-License-Identifier: MIT

"""End-to-end UI check in headless Firefox via WebDriver (geckodriver), against the simulated ctrlX.

    PLC_DATA_EXPLORER_FAKE=1 PLC_DATA_EXPLORER_CONFIG=<path of a file that doesn't exist yet> python3 -m app.main   # a FRESH backend each run
    geckodriver --port 4444            # Ubuntu's Firefox snap: /snap/bin/firefox.geckodriver --port 4444
    python3 tests/ui/ui_check.py <screenshot folder>    # with the Firefox snap: a folder under ~/snap/firefox/common

Plain WebDriver over HTTP (no selenium needed). Stop the backend and geckodriver by PID afterwards.
"""

import base64
import json
import os
import sys
import time
import urllib.request

WD = os.environ.get("WEBDRIVER", "http://127.0.0.1:4444")   # another geckodriver may hold 4444
PORT = int(os.environ.get("PLC_DATA_EXPLORER_PORT", "12736"))
URL = f"http://127.0.0.1:{PORT}/plc-data-explorer/?token=dev"
OUT = sys.argv[1] if len(sys.argv) > 1 else None
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
failures = []


def call(method, path, body=None):
    req = urllib.request.Request(WD + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with opener.open(req, timeout=60) as r:
        return json.loads(r.read())["value"]


sid = call("POST", "/session", {"capabilities": {"alwaysMatch": {"browserName": "firefox",
          "moz:firefoxOptions": {"args": ["-headless", "--width=1300", "--height=800"]}}}})["sessionId"]
S = f"/session/{sid}"


def js(script):
    return call("POST", S + "/execute/sync", {"script": script, "args": []})


def until(expr, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        if js("return (" + expr + ")"):
            return True
        time.sleep(0.2)
    return False


def check(cond, text):
    print(("ok   " if cond else "FAIL ") + text, flush=True)
    if not cond:
        failures.append(text)


def shot(name):
    if OUT:
        os.makedirs(OUT, exist_ok=True)
        with open(os.path.join(OUT, name + ".png"), "wb") as f:
            f.write(base64.b64decode(call("GET", S + "/screenshot")))


A = "plc/app/Application/sym/"


def api(method, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/plc-data-explorer/api/v1/" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer dev"})
    with opener.open(req, timeout=5) as r:
        return json.loads(r.read())


def val(path, scope="#tree"):
    """JS expression for the value cell of a variable."""
    return f"document.querySelector('{scope} .val[data-path=\"{A}{path}\"]')"


def text(path, scope="#tree"):
    return js(f"var e = {val(path, scope)}; return e ? e.querySelector('.txt').textContent : null")


def expand(path):
    js(f"document.querySelector('.row[data-path=\"{A}{path}\"] .arrow').click()")


def edit(path, value, scope="#tree"):
    """Click a value, type into the inline field and press Enter."""
    js(f"{val(path, scope)}.click()")
    if not until(f"{val(path, scope)}.querySelector('input[type=text]')", 3):
        return False
    js(f"var i = {val(path, scope)}.querySelector('input[type=text]'); i.value = {json.dumps(value)};"
       "i.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'}))")
    return True


def active(path, scope="#tree"):
    """Which boolean button is highlighted: 'TRUE', 'FALSE' or None."""
    return js(f"var b = {val(path, scope)}.querySelector('button.active'); return b ? b.textContent : null")


def bool_click(path, which, scope="#tree"):
    js(f"{val(path, scope)}.querySelector('button.{which}').click()")


def bool_disabled(path, scope="#tree"):
    return js(f"return [...{val(path, scope)}.querySelectorAll('button')].map(b => b.disabled).join()")


def watched():
    return [w["path"] for w in api("GET", "config")["watch"]]


def err_of(path, scope="#tree"):
    return js(f"var e = {val(path, scope)}.parentElement.querySelector('.err'); return e && !e.hidden ? e.textContent : ''")


try:
    call("POST", S + "/url", {"url": URL})
    check(until("document.querySelector('.row.app')"), "applications are listed")
    check(until(f"document.querySelector('.row[data-path=\"{A}PLC_PRG\"]')"), "first application is expanded to its POUs")
    check(js("return [...document.querySelectorAll('.row.app > .name')].map(e => e.firstChild.textContent).join()") == "Application,Legacy",
          "root labels are the application names (no sym level)")
    check("Symbol configuration" in js("return document.getElementById('tree').textContent"), "hint for an application without sym")
    check(js("return document.querySelectorAll('.val').length") == 0, "children are loaded lazily (no variables yet)")

    expand("PLC_PRG")
    check(until(val("PLC_PRG/nCounter")), "expanding loads the variables")
    first = text("PLC_PRG/nCounter")
    check(until(f"{val('PLC_PRG/nCounter')}.querySelector('.txt').textContent !== {json.dumps(first)}", 5), "live value changes (counter)")
    check("uint16" in js(f"return {val('PLC_PRG/nCounter')}.title"), "type shown as a tooltip")
    check(text("PLC_PRG/sMessage") == '"Ready"', "string format")
    check(text("PLC_PRG/eMode") == "Auto", "enum shows its name")
    check("enum E_Mode" in js(f"return {val('PLC_PRG/eMode')}.title"), "enum type in the tooltip")
    check(js(f"return document.querySelector('.row[data-path=\"{A}PLC_PRG/aSamples\"] .count').textContent") == "(5)"
          and js(f"return !document.querySelector('.val[data-path=\"{A}PLC_PRG/aSamples\"]')"), "array is a folder with a count, no value of its own")
    expand("GVL")
    check(until(val("GVL/bEmergencyStop")), "GVL loaded early")
    js(f"{val('PLC_PRG/bRun')}.scrollIntoView({{block: 'center'}})")
    shot("tree")

    # writing is off by default
    check(js("return document.getElementById('write-enable').checked") is False, "Write enabled is off by default")
    js(f"{val('PLC_PRG/sMessage')}.click()")
    time.sleep(0.4)
    check(js(f"return !{val('PLC_PRG/sMessage')}.querySelector('input[type=text]')"), "no edit field while writing is off")

    check(active("PLC_PRG/bRun") == "TRUE" and active("PLC_PRG/bAlarm") == "FALSE", "boolean buttons highlight the current value")
    check(bool_disabled("PLC_PRG/bRun") == "true,true", "boolean buttons are disabled while writing is off")
    bool_click("PLC_PRG/bRun", "f")
    time.sleep(0.5)
    check(active("PLC_PRG/bRun") == "TRUE" and api("POST", "values", {"paths": [A + "PLC_PRG/bRun"]})["values"][0]["value"] is True,
          "a disabled button writes nothing")

    js("document.getElementById('write-enable').click()")
    check(bool_disabled("PLC_PRG/bRun") == "false,false", "boolean buttons are enabled with writing on")
    check(edit("PLC_PRG/sMessage", "Hello"), "edit field opens with writing on")
    check(until(f"{val('PLC_PRG/sMessage')}.querySelector('.txt').textContent === '\"Hello\"'"), "Enter writes the string")
    check(api("POST", "values", {"paths": [A + "PLC_PRG/sMessage"]})["values"][0]["value"] == "Hello", "the backend has it")

    js(f"{val('PLC_PRG/nShort')}.click()")
    js(f"var i = {val('PLC_PRG/nShort')}.querySelector('input[type=text]'); i.value = '5'; i.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Escape'}}))")
    check(text("PLC_PRG/nShort") == "1200" and js(f"return !{val('PLC_PRG/nShort')}.querySelector('input[type=text]')"), "Esc cancels")

    edit("PLC_PRG/nSmall", "500")
    check(until(f"({val('PLC_PRG/nSmall')}.parentElement.querySelector('.err') || {{}}).textContent && true") and "int8" in err_of("PLC_PRG/nSmall"),
          "out-of-range value shows an inline error")
    js(f"{val('PLC_PRG/nSmall')}.querySelector('input[type=text]').dispatchEvent(new KeyboardEvent('keydown', {{key: 'Escape'}}))")
    edit("PLC_PRG/rTemp", "abc")
    check(until(f"({val('PLC_PRG/rTemp')}.parentElement.querySelector('.err').textContent).includes('not a number')"), "bad input shows an inline error")
    js(f"{val('PLC_PRG/rTemp')}.querySelector('input[type=text]').dispatchEvent(new KeyboardEvent('keydown', {{key: 'Escape'}}))")
    check(edit("PLC_PRG/rTemp", "3.25") and until(f"{val('PLC_PRG/rTemp')}.querySelector('.txt').textContent === '3.25'"), "float write")

    js(f"{val('PLC_PRG/nCounter')}.click()")
    time.sleep(0.4)
    check(js(f"return !{val('PLC_PRG/nCounter')}.querySelector('input[type=text]')"), "read-only variable has no edit field")

    # boolean buttons
    check(js(f"return getComputedStyle({val('PLC_PRG/bRun')}.querySelector('button.t')).display") != "none"
          and js(f"return {val('PLC_PRG/bRun')}.querySelectorAll('button').length") == 2, "boolean shows TRUE and FALSE buttons")
    bool_click("PLC_PRG/bRun", "t")
    time.sleep(0.4)
    check(active("PLC_PRG/bRun") == "TRUE", "clicking the active button does nothing")
    bool_click("PLC_PRG/bRun", "f")
    check(until(f"{val('PLC_PRG/bRun')}.querySelector('button.f').classList.contains('active')"), "FALSE button writes false and lights up")
    check(api("POST", "values", {"paths": [A + "PLC_PRG/bRun"]})["values"][0]["value"] is False, "the backend has false")
    api("PUT", "node?path=" + A + "PLC_PRG/bRun", {"value": True})
    check(until(f"{val('PLC_PRG/bRun')}.querySelector('button.t').classList.contains('active')"), "highlight follows a change made by the PLC")
    js(f"document.querySelector('.row[data-path=\"{A}PLC_PRG/bRun\"] .pin').click()")      # also in the watch list

    # permission denied
    check(until(val("GVL/bEmergencyStop")), "GVL loaded")
    bool_click("GVL/bEmergencyStop", "t")
    check(until(f"{val('GVL/bEmergencyStop')}.parentElement.querySelector('.err').textContent.includes('PERMISSION_DENIED')"),
          "DL_PERMISSION_DENIED shown inline")
    check(active("GVL/bEmergencyStop") == "FALSE" and bool_disabled("GVL/bEmergencyStop") == "false,false", "refused write leaves the old highlight, buttons usable again")
    expand("GVL/stConfig")
    check(until(val("GVL/stConfig/nId")), "nested struct expands")

    # enum drop-down
    check(text("GVL/eZone") == "Infeed", "GVL enum read")
    js(f"{val('GVL/eZone')}.click()")
    check(until(f"{val('GVL/eZone')}.querySelector('select')"), "enum edit shows a drop-down")
    until(f"{val('GVL/eZone')}.querySelectorAll('option').length === 3")        # the names arrive asynchronously
    check(js(f"return [...{val('GVL/eZone')}.querySelectorAll('option')].map(o => o.textContent).join()") == "Infeed,GoKart_1,GoKart_2",
          "drop-down lists the enum names")
    js(f"var s = {val('GVL/eZone')}.querySelector('select'); s.value = 'GoKart_1'; s.dispatchEvent(new Event('change'))")
    check(until(f"{val('GVL/eZone')}.querySelector('.txt').textContent === 'GoKart_1'"), "choosing a name writes the enum")
    check(api("POST", "values", {"paths": [A + "GVL/eZone"]})["values"][0]["value"] == "GoKart_1", "the backend has the enum name")

    # array elements
    expand("GVL/ctrl")
    check(until(f"document.querySelector('.row[data-path=\"{A}GVL/ctrl/POSE\"]')"), "ctrl loaded")
    expand("GVL/ctrl/POSE")
    check(until(val("GVL/ctrl/POSE/2")), "array elements load")
    check(js(f"return document.querySelector('.row[data-path=\"{A}GVL/ctrl/POSE/2\"] .name').firstChild.textContent") == "[2]", "elements are labelled [2]")
    check(edit("GVL/ctrl/POSE/2", "2.5") and until(f"{val('GVL/ctrl/POSE/2')}.querySelector('.txt').textContent === '2.5'"), "one array element is editable")
    shot("write")

    # search index status and the Refresh button
    check(until("/^Index: \\d+ variables, \\d\\d:\\d\\d:\\d\\d/.test(document.getElementById('index-status').textContent)", 10), "index status line after the page load")
    js("document.getElementById('index-refresh').click()")
    time.sleep(0.5)
    check(until("/^Index: \\d+ variables/.test(document.getElementById('index-status').textContent) && !document.getElementById('index-refresh').disabled", 10),
          "Refresh rebuilds the index and shows its status again")

    # suggestions
    def key(k, scope="document.getElementById('filter')"):
        js(f"{scope}.dispatchEvent(new KeyboardEvent('keydown', {{key: {json.dumps(k)}}}))")

    def sugs():
        return js("return [...document.querySelectorAll('#suggest .sug')].map(e => e.textContent).join()")

    def set_filter_raw(text):
        js(f"var f = document.getElementById('filter'); f.value = {json.dumps(text)}; f.dispatchEvent(new Event('input'))")

    def fval():
        return js("return document.getElementById('filter').value")

    def info():
        return js("return document.getElementById('filter-info').textContent")

    def active_sug():
        return js("var a = document.querySelector('#suggest .sug.active'); return a ? a.textContent : null")

    def list_hidden():
        return js("return document.getElementById('suggest').hidden")

    def fresh(text, n):
        """Type text and wait for its n suggestions."""
        set_filter_raw(text)
        return until(f"document.querySelectorAll('#suggest .sug').length === {n}")

    check(js("return document.getElementById('suggest-on').checked") is True, "Suggestions are on by default")
    check(fresh("g1", 2) and sugs() == "▸G1,▸PRG_G1_Pick", "typing shows suggestions, prefix matches first, folders marked")
    check(active_sug() is None, "nothing is highlighted at first")
    check(until("document.getElementById('filter-info').textContent === '2 matches'", 10), "the filtered tree follows the typed text")

    # 1. Down/Up preview in the box without a slash; the list and the tree stay as they are
    key("ArrowDown")
    check(fval() == "G1" and active_sug() == "▸G1", "arrow down fills the box with the first item, no slash")
    key("ArrowDown")
    check(fval() == "PRG_G1_Pick" and active_sug() == "▸PRG_G1_Pick", "arrow down again moves on")
    time.sleep(0.8)
    check(sugs() == "▸G1,▸PRG_G1_Pick" and info() == "2 matches", "the list is not re-queried and the tree is not updated while arrowing")
    shot("suggest-preview")
    key("ArrowUp")
    check(fval() == "G1", "arrow up goes back")

    # 5. Esc restores the typed text, a second Esc clears
    key("Escape")
    check(fval() == "g1" and list_hidden() is True, "Esc closes the list and restores the text typed before arrowing")
    check(js("return document.getElementById('tree').hidden") is True, "the first Esc leaves the filter on")
    key("Escape")
    check(fval() == "" and js("return document.getElementById('tree').hidden") is False, "a second Esc clears the filter")

    # 2. Enter is the final selection: no slash even for a folder, tree updated at once
    check(fresh("g1", 2), "suggestions again")
    time.sleep(0.6)
    key("ArrowDown")
    key("ArrowDown")
    key("Enter")
    check(fval() == "PRG_G1_Pick" and list_hidden() is True, "Enter keeps the filled text, adds no slash and closes the list")
    check(until("document.getElementById('filter-info').textContent === '1 match'", 0.25), "the tree is updated right away (no debounce)")
    check(js(f"return !!document.querySelector('#ftree .row.match[data-path=\"{A}PRG_G1_Pick\"]')"), "the selected folder is the match")
    key("Enter")
    check(fval() == "PRG_G1_Pick" and list_hidden() is True, "Enter without a highlight uses the typed text")

    # 3. "/" on a highlighted folder: fill, add the slash, update the tree, children without a highlight
    check(fresh("g1", 2), "suggestions again")
    time.sleep(0.6)
    key("ArrowDown")
    key("ArrowDown")
    key("/")
    check(fval() == "PRG_G1_Pick/", "'/' on a highlighted folder fills it and appends a slash")
    check(until("document.getElementById('filter-info').textContent === '1 match'", 0.25), "and updates the tree at once")
    check(until("document.querySelectorAll('#suggest .sug').length === 2") and sugs() == "\u2022bBusy,\u2022rPos", "the next level is suggested")
    check(active_sug() is None, "with nothing highlighted")
    # a leaf with "/": the same as Enter, no slash
    check(fresh("g1/gantrysettings/rsp", 1), "one variable suggested")
    key("ArrowDown")
    key("/")
    check(fval() == "g1/gantrysettings/rSpeed" and list_hidden() is True, "'/' on a highlighted leaf selects it like Enter (no slash)")
    # '/' with nothing highlighted is an ordinary character
    check(fresh("g1", 2), "suggestions again")
    check(js("return document.getElementById('filter').dispatchEvent(new KeyboardEvent('keydown', {key: '/', cancelable: true}))") is True,
          "'/' without a highlight is not intercepted")

    # 4. Typing after arrowing continues from the filled text
    key("ArrowDown")
    check(fval() == "G1", "preview before typing on")
    set_filter_raw("G1/gan")
    check(until("document.querySelectorAll('#suggest .sug').length === 1") and sugs() == "▸GantrySettings" and active_sug() is None,
          "typing resets the highlight and narrows the suggestions from the filled text")
    key("Escape")
    check(fval() == "G1/gan" and list_hidden() is True, "Esc after typing keeps what was typed")
    key("Escape")

    # 6. Tab: like '/' for a folder, like Enter for a leaf
    check(fresh("g1", 2), "suggestions again")
    key("Tab")
    check(fval() == "G1/" and until("document.querySelectorAll('#suggest .sug').length > 3"), "Tab on a folder (first item when none is highlighted) continues with its children")
    check(fresh("g1/gantrysettings/rsp", 1), "one variable suggested")
    key("ArrowDown")
    key("Tab")
    check(fval() == "g1/gantrysettings/rSpeed" and list_hidden() is True, "Tab on a leaf selects it, no slash")

    # 7. a mouse click selects like Enter (no slash)
    check(fresh("alimits/", 4) and sugs() == "\u2022[0],\u2022[1],\u2022[2],\u2022[3]", "array elements are suggested as [n]")
    js("document.querySelectorAll('#suggest .sug')[2].dispatchEvent(new MouseEvent('mousedown', {bubbles: true}))")
    check(fval() == "alimits/[2]" and list_hidden() is True, "a mouse click selects without a slash")
    check(until("document.getElementById('filter-info').textContent === '1 match'", 3), "and the tree shows the element")
    js("document.getElementById('suggest-on').click()")
    set_filter_raw("g1/")
    time.sleep(0.8)
    check(js("return document.getElementById('suggest').hidden") is True, "no list with Suggestions off")
    check(js("return localStorage.getItem('pde.suggest')") == "false", "the switch is remembered in the browser")
    check(until("document.getElementById('filter-info').textContent.includes('match')", 10), "the filtered tree still works")
    js("document.getElementById('suggest-on').click()")
    js("document.getElementById('filter-clear').click()")

    # path filter shown as a pruned tree
    def set_filter(text):
        js(f"var f = document.getElementById('filter'); f.value = {json.dumps(text)}; f.dispatchEvent(new Event('input'))")

    def row(path, scope="#ftree"):
        return f"document.querySelector('{scope} .row[data-path=\"{A}{path}\"]')"

    set_filter("g1")
    check(until("document.getElementById('filter-info').textContent === '2 matches'", 10), "filter says '2 matches'")
    check(js("return document.getElementById('tree').hidden") is True, "the filtered tree replaces the normal tree")
    check(js(f"return {row('G1')}.classList.contains('match') && {row('PRG_G1_Pick')}.classList.contains('match')"), "matched nodes are marked")
    check(until(f"{row('G1/GantrySettings')} && {row('G1/nState')} && {row('PRG_G1_Pick/rPos')}"), "matched nodes are opened one level")
    check(js(f"return !{row('GVL')} && !{row('PLC_PRG')}"), "other nodes are pruned")
    check(js(f"return !{row('G1/GantrySettings/rSpeed')}"), "deeper folders stay closed")
    check(text("G1/nState", "#ftree") == "3", "values are shown in the filtered tree")
    shot("filter")
    js(f"{row('G1/GantrySettings')}.querySelector('.arrow').click()")
    check(until(val("G1/GantrySettings/rSpeed", "#ftree")), "a deeper folder opens on click, unfiltered")
    check(until(row("G1/GantrySettings/eZone")) and until(row("G1/GantrySettings/aLimits")), "everything below it is listed")

    set_filter("g1/gantrysettings")
    check(until("document.getElementById('filter-info').textContent === '1 match'", 10), "narrowed query: 1 match")
    check(until(val("G1/GantrySettings/rSpeed", "#ftree")), "only that subtree, opened one level")
    check(js(f"return !{row('PRG_G1_Pick')} && !{row('G1/nState')} && {row('G1/GantrySettings/stPid')} && !{row('G1/GantrySettings/stPid/rKp')}"),
          "siblings are pruned and the struct stays closed")
    check(edit("G1/GantrySettings/rSpeed", "300", "#ftree") and until(f"{val('G1/GantrySettings/rSpeed', '#ftree')}.querySelector('.txt').textContent === '300'"),
          "a value is editable in the filtered tree")
    check(api("POST", "values", {"paths": [A + "G1/GantrySettings/rSpeed"]})["values"][0]["value"] == 300.0, "the backend has it")
    bool_click("G1/GantrySettings/bEnabled", "t", "#ftree")
    check(until(f"{val('G1/GantrySettings/bEnabled', '#ftree')}.querySelector('button.t').classList.contains('active')"), "TRUE/FALSE buttons work in the filtered tree")
    js(f"{val('G1/GantrySettings/eZone', '#ftree')}.click()")
    check(until(f"{val('G1/GantrySettings/eZone', '#ftree')}.querySelector('select')"), "enum drop-down in the filtered tree")
    js(f"{val('G1/GantrySettings/eZone', '#ftree')}.querySelector('select').dispatchEvent(new KeyboardEvent('keydown', {{key: 'Escape'}}))")
    shot("filter2")

    set_filter("alimits/[2]")
    check(until(row("G1/GantrySettings/aLimits/2"), 10) and js("return document.getElementById('filter-info').textContent") == "1 match",
          "array element found as [2]")
    check(js(f"return {row('G1/GantrySettings/aLimits/2')}.querySelector('.name').firstChild.textContent") == "[2]", "element shown as [2]")
    set_filter("G1/nothing")
    check(until("document.getElementById('filter-info').textContent.startsWith('No match')", 10), "no match is reported")

    set_filter("TEMP")
    check(until("document.getElementById('filter-info').textContent === '31 matches'", 10), "case-insensitive search over the whole tree")

    js("document.getElementById('filter-clear').click()")
    check(js("return document.getElementById('tree').hidden") is False and js("return document.getElementById('results').hidden") is True
          and js("return document.getElementById('filter').value") == "", "clearing restores the normal tree")
    check(js(f"return {val('GVL/ctrl/POSE/2')} !== null && {val('GVL/ctrl/POSE/2')}.offsetParent !== null"), "its expand state is kept")
    set_filter("rmax")
    check(until("document.getElementById('filter-info').textContent === '1 match'", 10), "filter again")
    key("Escape")                                   # the first Esc closes the suggestions, the second clears the filter
    check(js("return document.getElementById('suggest').hidden"), "Esc closes the suggestion list")
    key("Escape")
    check(js("return document.getElementById('tree').hidden") is False, "Esc clears the filter")

    # watch list
    js(f"document.querySelector('.row[data-path=\"{A}GVL/rSetpoint\"] .pin').click()")
    check(until(f"document.querySelector('#watch .wrow')"), "pinned variable appears in the watch list")
    js(f"document.querySelector('.row[data-path=\"{A}PLC_PRG/rSine\"] .pin').click()")
    check(until("document.querySelectorAll('#watch .wrow').length === 3"), "second pin")
    sine = text("PLC_PRG/rSine", "#watch")
    check(until(f"document.querySelector('#watch .val[data-path=\"{A}PLC_PRG/rSine\"] .txt').textContent !== {json.dumps(sine)}", 5), "watch values are live")
    check(active("PLC_PRG/bRun", "#watch") == "TRUE", "boolean buttons in the watch list")
    bool_click("PLC_PRG/bRun", "f", "#watch")
    check(until(f"{val('PLC_PRG/bRun', '#watch')}.querySelector('button.f').classList.contains('active')"), "watch list button writes")
    check(edit("GVL/rSetpoint", "77", "#watch") and until(f"{val('GVL/rSetpoint', '#watch')}.querySelector('.txt').textContent === '77'"),
          "watch list value is editable")
    check(watched() == [A + "PLC_PRG/bRun", A + "GVL/rSetpoint", A + "PLC_PRG/rSine"], "watch list saved in the configuration")
    shot("watch")

    # reload: write switch is off again, watch list stays
    call("POST", S + "/url", {"url": URL})
    check(until("document.querySelectorAll('#watch .wrow').length === 3"), "watch list is back after a reload")
    check(until(f"{val('PLC_PRG/bRun', '#watch')}.querySelector('button.active')") and bool_disabled("PLC_PRG/bRun", "#watch") == "true,true",
          "watch list booleans are disabled after a reload (writing off)")
    check(js("return document.getElementById('write-enable').checked") is False, "write switch is off after a reload")
    shot("watch-reload")
    js("document.querySelectorAll('#watch .wrow .icon')[0].click()")
    js("document.querySelectorAll('#watch .wrow .icon')[0].click()")
    check(until("document.querySelectorAll('#watch .wrow').length === 1"), "watch entries removed")
    check(watched() == [A + "PLC_PRG/rSine"], "removal saved")

    # a pinned folder is a group in the watch list
    js("document.getElementById('write-enable').click()")
    js(f"document.querySelector('#tree .row[data-path=\"{A}G1\"] .pin').click()")
    check(until(f"document.querySelector('#watch .wgroup[data-path=\"{A}G1\"]')"), "pinning a folder adds a group")
    check(js("return document.querySelectorAll('#watch .wgroup .val').length") == 0, "a closed group shows no values")
    check([w for w in api("GET", "config")["watch"] if w["path"] == A + "G1"][0]["type"] == "folder", "the folder entry is saved with its type")
    js(f"document.querySelector('#watch .wgroup .row[data-path=\"{A}G1\"] .arrow').click()")
    check(until(val("G1/nState", "#watch")), "opening the group lists its children with values")
    check(until(f"document.querySelector('#watch .wgroup .row[data-path=\"{A}G1/GantrySettings\"]')"), "sub-folders are listed")
    check(js(f"return !{val('G1/GantrySettings/rSpeed', '#watch')}"), "sub-folders stay closed until clicked")
    js(f"document.querySelector('#watch .wgroup .row[data-path=\"{A}G1/Drive\"] .arrow').click()")
    check(until(val("G1/Drive/rTorque", "#watch")), "a sub-folder opens on click")
    t1 = text("G1/Drive/rTorque", "#watch")
    check(until(f"{val('G1/Drive/rTorque', '#watch')}.querySelector('.txt').textContent !== {json.dumps(t1)}", 5), "values in the group are live")
    js(f"document.querySelector('#watch .wgroup .row[data-path=\"{A}G1/GantrySettings\"] .arrow').click()")
    check(until(val("G1/GantrySettings/rSpeed", "#watch")), "the struct opens too")
    check(edit("G1/GantrySettings/rSpeed", "310", "#watch") and until(f"{val('G1/GantrySettings/rSpeed', '#watch')}.querySelector('.txt').textContent === '310'"),
          "a value is editable inside the group")
    bool_click("G1/GantrySettings/bEnabled", "f", "#watch")
    check(until(f"{val('G1/GantrySettings/bEnabled', '#watch')}.querySelector('button.f').classList.contains('active')"), "TRUE/FALSE buttons work inside the group")
    shot("watch-group")
    call("POST", S + "/url", {"url": URL})
    check(until(val("G1/nState", "#watch")), "after a reload the group is back and open")
    check(js("return document.getElementById('write-enable').checked") is False, "write switch is off again")
    check(js(f"return !{val('G1/GantrySettings/rSpeed', '#watch')}"), "its sub-folders start closed again")
    js(f"document.querySelector('#watch .wgroup .row[data-path=\"{A}G1\"] .arrow').click()")
    check(until("[...document.querySelectorAll('#watch .wgroup .val')].every(e => e.offsetParent === null)"), "collapsing hides the values (they are no longer polled)")
    js(f"document.querySelector('#watch .wgroup .row[data-path=\"{A}G1\"] .icon').click()")
    check(until("!document.querySelector('#watch .wgroup')") and A + "G1" not in watched(), "the group is removed")

    # project sync window (the simulated backend creates a PLC and an I/O sync set in data/solution)
    js("document.getElementById('sync-open').click()")
    check(until("document.getElementById('sync-dlg').open && document.querySelectorAll('#sync-body .sync-tool').length === 2"),
          "Project sync opens with PLC Engineering and I/O Engineering")
    check(js("return document.getElementById('sync-body').textContent.includes('Untitled3_controller.project')"), "the PLC download is named _controller")
    check(js("return document.getElementById('sync-body').textContent.includes('Untitled1_controller.io.project')"), "the I/O download keeps .io.project")
    check(js("return [...document.querySelectorAll('#sync-body table.settings th')].slice(0,3).map(e => e.textContent).join('|') === 'Setting|Value|Note'"),
          "status is a Setting | Value | Note table")
    check(js("return [...document.querySelectorAll('#sync-dlg button')].every(b => b.title)"), "every button in the window has a hint")
    js("document.querySelector('#sync-body .sync-tool button.withicon').click()")
    check(until("(document.querySelector('#sync-body .dlmsg') || {}).textContent === 'saved as Untitled3_controller.project'"),
          "Download fetches the project over WebDAV")
    shot("project-sync")
    js("document.getElementById('sync-close').click()")
    check(until("!document.getElementById('sync-dlg').open"), "the window closes")

    # narrow screen
    call("POST", S + "/window/rect", {"width": 420, "height": 800})
    time.sleep(0.5)
    check(js("return document.documentElement.scrollWidth <= window.innerWidth + 1"), "no horizontal scroll on a narrow screen")
    check(js("var w = document.getElementById('watch-card').getBoundingClientRect(), t = document.getElementById('tree-card').getBoundingClientRect(); return w.top >= t.bottom - 1"),
          "watch list moves below the tree")
    shot("narrow")
    js("document.getElementById('sync-open').click()")
    check(until("document.querySelectorAll('#sync-body .sync-tool').length === 2"), "Project sync opens on a narrow screen")
    check(js("var d = document.getElementById('sync-dlg'); return d.scrollWidth <= d.clientWidth + 1 && document.documentElement.scrollWidth <= window.innerWidth + 1"),
          "the sync window has no horizontal scroll on a narrow screen")
    shot("project-sync-narrow")
finally:
    call("DELETE", S)

print("FAILED: " + "; ".join(failures) if failures else "ALL OK")
sys.exit(1 if failures else 0)
