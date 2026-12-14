// Exercise real capability decisions and partially initialized renderer cleanup.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { afterEach, describe, it } from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { shouldAnimate } from '../src/hero/fallback.ts';

const originals = new Map(['window', 'navigator', 'document'].map(key =>
  [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
afterEach(() => {
  for (const [key, descriptor] of originals) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
});
function browser({ gpu, gl = null, reduced = false, search = '', cores = 8 } = {}) {
  const counts = { contexts: 0, released: 0 };
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    matchMedia: () => ({ matches: reduced }), location: { search },
  }});
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {
    hardwareConcurrency: cores, ...(gpu === undefined ? {} : { gpu }),
  }});
  Object.defineProperty(globalThis, 'document', { configurable: true, value: {
    createElement: () => ({ getContext: () => {
      counts.contexts++;
      if (gl instanceof Error) throw gl;
      return gl ? { getExtension: () => ({ loseContext() { counts.released++; } }) } : null;
    }}),
  }});
  return counts;
}
describe('hero capability fallback', () => {
  it('keeps the poster outside a browser', async () => {
    delete globalThis.window;
    assert.deepEqual(await shouldAnimate(), { ok: false, reason: 'no-browser-environment' });
  });
  it('honors reduced motion before requesting graphics', async () => {
    const state = browser({ reduced: true, gpu: { requestAdapter() { throw new Error('unexpected probe'); } } });
    assert.equal((await shouldAnimate()).reason, 'prefers-reduced-motion');
    assert.equal(state.contexts, 0);
  });
  it('honors the existing explicit poster mode', async () => {
    browser({ search: '?hero=off' });
    assert.equal((await shouldAnimate()).reason, 'query-hero-off');
  });
  it('preserves the low-power hardware gate', async () => {
    browser({ cores: 2 });
    assert.equal((await shouldAnimate()).reason, 'low-core-count');
  });
  it('rejects an advertised WebGPU API with no adapter and no WebGL', async () => {
    browser({ gpu: { async requestAdapter() { return null; } } });
    assert.deepEqual(await shouldAnimate(), { ok: false, reason: 'no-gpu-backend' });
  });
  it('falls back safely when adapter discovery rejects', async () => {
    browser({ gpu: { async requestAdapter() { throw new Error('adapter unavailable'); } } });
    assert.equal((await shouldAnimate()).ok, false);
  });
  it('keeps usable WebGPU available without allocating a WebGL probe', async () => {
    const state = browser({ gpu: { async requestAdapter() { return {}; } } });
    assert.equal((await shouldAnimate()).ok, true);
    assert.equal(state.contexts, 0);
  });
  it('allows compatibility-only WebGPU when WebGL2 is unavailable', async () => {
    const state = browser({ gpu: {
      async requestAdapter(options) {
        return options?.featureLevel === 'compatibility' ? {} : null;
      },
    }, gl: null });
    assert.deepEqual(await shouldAnimate(), { ok: true, reason: 'ready' });
    assert.equal(state.contexts, 0);
  });
  it('uses WebGL when WebGPU has no adapter and releases the probe', async () => {
    const state = browser({ gpu: { async requestAdapter() { return null; } }, gl: true });
    assert.equal((await shouldAnimate()).ok, true);
    assert.equal(state.contexts, 1);
    assert.equal(state.released, 1);
  });
  it('uses WebGL when adapter discovery rejects', async () => {
    const state = browser({ gpu: { async requestAdapter() { throw new Error('adapter unavailable'); } }, gl: true });
    assert.equal((await shouldAnimate()).ok, true);
    assert.equal(state.released, 1);
  });
  it('keeps the poster when WebGL context creation throws', async () => {
    browser({ gl: new Error('context denied') });
    assert.equal((await shouldAnimate()).ok, false);
  });
  it('keeps the poster on a browser capability access failure', async () => {
    browser();
    window.matchMedia = () => { throw new Error('capability unavailable'); };
    assert.equal((await shouldAnimate()).ok, false);
  });
});

describe('hero initialization failure', () => {
  for (const disposeRejects of [false, true]) {
    it(`cleans partial graphics without restarting init (backend cleanup rejects: ${disposeRejects})`, async () => {
      const events = { initialized: 0, backendDisposed: 0, rendererDisposed: 0, disconnected: 0 };
      const listeners = new Map();
      const poster = { hidden: false };
      const fakeWindow = {
        IntersectionObserver: true,
        addEventListener(name, callback) { listeners.set(name, callback); },
        removeEventListener(name, callback) {
          assert.equal(listeners.get(name), callback);
          listeners.delete(name);
        },
      };
      class Renderer {
        backend = { async dispose() {
          events.backendDisposed++;
          if (disposeRejects) throw new Error('backend was only partially initialized');
        }};
        async init() { events.initialized++; throw new Error('no graphics context'); }
        dispose() {
          events.rendererDisposed++;
          throw new Error('renderer cleanup would re-enter failed initialization');
        }
      }
      const module = { exports: {} };
      const source = ts.transpileModule(
        readFileSync(new URL('../src/hero/mount.ts', import.meta.url), 'utf8'),
        { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
      ).outputText;
      vm.runInNewContext(source, {
        exports: module.exports,
        require(name) {
          if (name.startsWith('three/')) return { __esModule: true, default: Renderer };
          if (name === './fallback') return { shouldAnimate: () => ({ ok: true, reason: 'ready' }) };
          if (name === './scene') return { createHeroScene() { throw new Error('scene must not start'); } };
          throw new Error(`unexpected module: ${name}`);
        },
        window: fakeWindow,
        document: { querySelector: () => ({}) },
        IntersectionObserver: class {
          observe() {}
          disconnect() { events.disconnected++; }
        },
      });
      const dispose = await module.exports.default({ parentElement: { querySelector: () => poster } });
      assert.equal(typeof dispose, 'function');
      dispose();
      assert.deepEqual(events, { initialized: 1, backendDisposed: 1, rendererDisposed: 0, disconnected: 1 });
      assert.equal(listeners.size, 0);
      assert.equal(poster.hidden, false);
    });
  }
});
