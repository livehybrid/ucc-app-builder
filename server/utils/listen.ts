import type { Server } from 'node:http';
import type { Express } from 'express';

/**
 * Start `app` on `port` and resolve once it is listening.
 *
 * Express 5's app.listen() passes a bind failure (EADDRINUSE, EACCES) to its
 * callback instead of emitting an unhandled 'error' event, so a callback that
 * ignores its argument reports "running" on a port it never bound, and the
 * process then exits with status 0. This rejects instead.
 */
export function listen(app: Express, port: number | string): Promise<Server> {
  return new Promise((resolve, reject) => {
    const server: Server = app.listen(Number(port), (err?: Error) => {
      if (err) reject(err);
      else resolve(server);
    });
  });
}
