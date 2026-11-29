// @vitest-environment node
import { describe, it, expect, afterEach } from 'vitest';
import express from 'express';
import net from 'node:net';
import type { AddressInfo } from 'node:net';
import type { Server } from 'node:http';
import { listen } from './listen';

const open: Array<{ close: (cb: () => void) => unknown }> = [];

afterEach(async () => {
  await Promise.all(open.splice(0).map((s) => new Promise<void>((r) => s.close(() => r()))));
});

describe('listen', () => {
  it('resolves with a server that is actually bound to the port', async () => {
    const server: Server = await listen(express(), 0);
    open.push(server);
    expect(server.listening).toBe(true);
    expect((server.address() as AddressInfo).port).toBeGreaterThan(0);
  });

  it('rejects with EADDRINUSE when the port is already taken', async () => {
    // Hold the port with a plain net server, which listen() never touches.
    const holder = net.createServer();
    await new Promise<void>((r) => holder.listen(0, '0.0.0.0', () => r()));
    open.push(holder);
    const port = (holder.address() as AddressInfo).port;

    await expect(listen(express(), port)).rejects.toMatchObject({ code: 'EADDRINUSE' });
  });
});
