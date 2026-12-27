// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { REST_API_POLLING_SCRIPT } from './rest-api-polling';

// Runs the generated script against stub splunklib/requests modules, with an
// API URL that carries a key in the query string and in user:pass@, and prints
// every line the add-on would log as JSON.
const HARNESS = `
import json, sys, types
sys.dont_write_bytecode = True

class Script: pass
class Scheme:
    def __init__(self, *a, **k): pass
    def add_argument(self, *a, **k): pass
class Argument:
    data_type_string = data_type_number = 0
    def __init__(self, *a, **k): pass
class Event: pass
modinput = types.ModuleType("splunklib.modularinput")
modinput.Script, modinput.Scheme, modinput.Argument, modinput.Event = Script, Scheme, Argument, Event
sys.modules["splunklib"] = types.ModuleType("splunklib")
sys.modules["splunklib.modularinput"] = modinput

class Timeout(Exception): pass
class HTTPError(Exception): pass
class ConnectionError(Exception): pass
requests = types.ModuleType("requests")
requests.exceptions = types.SimpleNamespace(Timeout=Timeout, HTTPError=HTTPError, ConnectionError=ConnectionError)
sys.modules["requests"] = requests

URL = "https://user:PASSWORD_VALUE@api.example.com:8443/v1/items?apikey=KEY_VALUE&page=1"

class Response:
    def raise_for_status(self): pass
    def json(self): return [{"a": 1}]

class Writer:
    def __init__(self): self.lines = []
    def log(self, level, msg): self.lines.append(level + " " + msg)
    def write_event(self, event): pass

def run(get):
    requests.get = get
    ew = Writer()
    ns = {"__name__": "generated", "__file__": sys.argv[1]}
    exec(compile(open(sys.argv[1]).read(), "generated", "exec"), ns)
    inp = ns["RestApiPollingInput"]()
    items = types.SimpleNamespace(inputs={"in1": {"api_url": URL, "api_key": "", "request_timeout": "5"}})
    inp.stream_events(items, ew)
    return ew.lines

def quoting_error(url, **kw):
    # what urllib3 does: the failed path and query are in the message
    raise ConnectionError("HTTPSConnectionPool(host='api.example.com', port=8443): Max retries exceeded with url: /v1/items?apikey=KEY_VALUE&page=1")

def timeout(url, **kw): raise Timeout()
def ok(url, **kw): return Response()
def other(url, **kw): raise RuntimeError("bad url " + URL)

print(json.dumps({"ok": run(ok), "timeout": run(timeout), "connection": run(quoting_error), "other": run(other)}))
`;

function run(): Record<string, string[]> {
  const dir = mkdtempSync(join(tmpdir(), 'rest-api-polling-'));
  try {
    const script = join(dir, 'generated.py');
    const harness = join(dir, 'harness.py');
    writeFileSync(script, REST_API_POLLING_SCRIPT);
    writeFileSync(harness, HARNESS);
    return JSON.parse(execFileSync('python3', ['-I', harness, script], { encoding: 'utf8' }));
  } finally {
    rmSync(dir, { recursive: true });
  }
}

describe('REST API polling template logging', () => {
  const logs = run();
  const all = Object.values(logs).flat().join('\n');

  it('positive control: the harness reaches the log lines under test', () => {
    expect(logs.ok.join('\n')).toContain('Polling API: https://api.example.com/v1/items');
    expect(logs.ok.join('\n')).toContain(
      'Successfully collected 1 events from https://api.example.com/v1/items'
    );
    expect(logs.timeout.join('\n')).toContain('timed out');
    expect(logs.connection.join('\n')).toContain(
      'Connection error for https://api.example.com/v1/items'
    );
    expect(logs.other.join('\n')).toContain('Error collecting from in1');
  });

  it('never logs the key in the query string', () => {
    expect(all).not.toContain('KEY_VALUE');
    expect(all).not.toContain('apikey=');
  });

  it('never logs the user:password part of the URL', () => {
    expect(all).not.toContain('PASSWORD_VALUE');
    expect(all).not.toContain('user:');
  });
});
