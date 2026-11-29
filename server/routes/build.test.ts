// @vitest-environment node
import { describe, it, expect, beforeAll, afterAll } from 'vitest';
import express from 'express';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import type { Server } from 'node:http';
import { buildRouter } from './build';

// setupTests.ts stubs global.fetch; use node http directly for real requests.
// `body` undefined sends a POST with no body and no Content-Type, which
// express.json() leaves unparsed: Express 5 then leaves req.body undefined
// (Express 4 set it to {}).
function httpPost(url: string, body?: unknown): Promise<{ status: number; body: string }> {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const headers: Record<string, string | number> = {};
    const data = body === undefined ? '' : JSON.stringify(body);
    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      headers['Content-Length'] = Buffer.byteLength(data);
    }
    const req = http.request(
      { hostname: u.hostname, port: u.port, path: u.pathname, method: 'POST', headers },
      (res) => {
        let chunks = '';
        res.setEncoding('utf-8');
        res.on('data', (c) => (chunks += c));
        res.on('end', () => resolve({ status: res.statusCode ?? 0, body: chunks }));
      }
    );
    req.on('error', reject);
    req.end(data);
  });
}

describe('build routes without a JSON body', () => {
  let server: Server;
  let base: string;

  beforeAll(async () => {
    const app = express();
    app.use(express.json());
    app.use('/api', buildRouter);
    server = app.listen(0);
    await new Promise<void>((r) => server.once('listening', () => r()));
    base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  });

  afterAll(() => {
    server.close();
  });

  // Positive control: the same rejection with an empty JSON object, which
  // every Express version parses into {}.
  it('POST /api/build with {} is a 400 asking for files', async () => {
    const res = await httpPost(`${base}/api/build`, {});
    expect(res.status).toBe(400);
    expect(JSON.parse(res.body).error).toBe('Files array is required');
  });

  it('POST /api/build with no body is a 400 asking for files, not a 500', async () => {
    const res = await httpPost(`${base}/api/build`);
    expect(res.status).toBe(400);
    expect(JSON.parse(res.body).error).toBe('Files array is required');
  });

  it('POST /api/validate with no body is a 400 asking for globalConfig, not a 500', async () => {
    const res = await httpPost(`${base}/api/validate`);
    expect(res.status).toBe(400);
    expect(JSON.parse(res.body).error).toBe('globalConfig is required');
  });

  it('GET /api/build/:buildId for an unknown id is a 404', async () => {
    const res = await new Promise<number>((resolve, reject) => {
      http
        .get(`${base}/api/build/not-a-build`, (r) => {
          r.resume();
          resolve(r.statusCode ?? 0);
        })
        .on('error', reject);
    });
    expect(res).toBe(404);
  });
});
