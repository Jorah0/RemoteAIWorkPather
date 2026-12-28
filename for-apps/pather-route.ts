/** Which computer answers an app's AI request. Copy this file into the app: the app chooses, Pather only receives.
 *
 *     const base = await route(address, model);   // just before each request; then ask `${base}/api/chat` as always
 *
 *  address, from the app's own settings:
 *    http://...   used as it is
 *    auto         the best computer that is ready and has the model: free before busy with AI, then the model already open,
 *                 the fewest answers being made, the largest graphics card
 *    pc:<name>    that linked computer while it is ready and has the model, else this one
 *  Other computers are those linked in Denwright that share with this one. */
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

export const HERE = 'http://127.0.0.1:11434';
export interface Status { ready: boolean; load: string; active: number; models: string[]; open: string[]; vision: string[]; memory: number }
export interface Computer { name: string; base: string; status: Status | null }

/** Whether an address leaves the choice to route(). */
export const isRoute = (address: string): boolean => /^\s*(auto\s*$|pc:)/i.test(address);

export async function linked(): Promise<{ name: string; base: string }[]> {
  for (const folder of ['Denwright', 'LinkLauncher']) { // Denwright's first name; an early installation still keeps its files there
    try {
      const text = await readFile(join(process.env.LOCALAPPDATA ?? '', folder, 'ollama-links.json'), 'utf8');
      const rows = JSON.parse(text.replace(/^\uFEFF/, '')) as { name: unknown; port: unknown }[];
      return rows.filter((r) => Number.isInteger(r.port)).slice(0, 32).map((r) => ({ name: String(r.name), base: `http://127.0.0.1:${r.port}` }));
    } catch {
      // not there, or being written
    }
  }
  return [];
}

/** address: until when it counts, and its status. A computer that is off is not waited for at every request. */
const seen = new Map<string, { until: number; status: Status | null }>();

/** Another computer didn't finish a request: not chosen for a minute. Ask HERE once instead. */
export const failed = (base: string): void => {
  if (base !== HERE) seen.set(base, { until: performance.now() + 60000, status: null });
};

async function status(base: string): Promise<Status | null> {
  const known = seen.get(base);
  if (known && performance.now() < known.until) return known.status;
  const now = await ask(base);
  seen.set(base, { until: performance.now() + (now ? 3000 : base === HERE ? 0 : 60000), status: now });
  return now;
}

async function ask(base: string): Promise<Status | null> {
  try {
    const r = await fetch(`${base}/pather/status`, { signal: AbortSignal.timeout(4000), redirect: 'error' });
    if (!r.ok || !r.body) return null;
    let text = '';
    const letters = new TextDecoder();
    for await (const part of r.body) {
      text += letters.decode(part, { stream: true });
      if (text.length > 1 << 20) return null; // nobody has that many models
    }
    const d = JSON.parse(text) as Status;
    if ([d.active, d.memory].some((n) => typeof (n || 0) !== 'number')) return null;
    const names = (v: unknown): string[] => (Array.isArray(v) ? v : []).filter((m): m is string => typeof m === 'string' && m.length <= 200).slice(0, 500);
    return { ...d, models: names(d.models), open: names(d.open), vision: names(d.vision) };
  } catch {
    return null; // off, not lending, or without Pather
  }
}

/** This computer first, with the name ''; for a list in the app's settings. */
export async function computers(): Promise<Computer[]> {
  const rows = [{ name: '', base: HERE }, ...(await linked())];
  return Promise.all(rows.map(async (r) => ({ ...r, status: await status(r.base) })));
}

export async function route(address: string, model: string): Promise<string> {
  const want = address.trim();
  if (!isRoute(want)) return want || HERE;
  const low = model.toLowerCase();
  const name = low.slice(low.lastIndexOf('/') + 1).includes(':') ? low : `${low}:latest`;
  const ready = (await computers()).filter((c): c is Computer & { status: Status } => c.status?.ready === true && c.status.models.includes(name));
  if (want.toLowerCase() !== 'auto') return ready.find((c) => c.name && c.name.toLowerCase() === want.slice(3).trim().toLowerCase())?.base ?? HERE;
  const rank = ({ name: pc, status: s }: Computer & { status: Status }) =>
    [s.load === 'free' ? 0 : 1, s.open.includes(name) ? 0 : 1, s.active || 0, pc ? 1 : 0, -(s.memory || 0)];
  ready.sort((a, b) => { const x = rank(a), y = rank(b); return x.map((v, i) => v - y[i]!).find((d) => d) ?? 0; });
  return ready[0]?.base ?? HERE;
}
