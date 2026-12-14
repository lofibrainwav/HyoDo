// Capability gate for the hero scene. Unsupported browsers keep the static
// poster; feature-name presence alone does not prove usable graphics.
const MIN_USEFUL_CORES = 2;

export interface AnimateDecision {
	ok: boolean;
	reason: string;
}

async function hasWebGPUAdapter(): Promise<boolean> {
	try {
		const gpu = (navigator as Navigator & {
			gpu?: { requestAdapter?: (options: { featureLevel: 'compatibility' }) => Promise<unknown> };
		}).gpu;
		// Match Three's WebGPU backend so compatibility-only adapters can animate.
		return Boolean(await gpu?.requestAdapter?.({ featureLevel: 'compatibility' }));
	} catch {
		return false;
	}
}

function hasWebGL2(): boolean {
	try {
		const canvas = document.createElement('canvas');
		const context = canvas.getContext('webgl2');
		if (!context) return false;
		// Detection must not keep an unused graphics context alive.
		context.getExtension('WEBGL_lose_context')?.loseContext();
		return true;
	} catch {
		return false;
	}
}

/** Decide whether to animate; any unavailable capability keeps the poster. */
export async function shouldAnimate(): Promise<AnimateDecision> {
	try {
		if (typeof window === 'undefined' || typeof navigator === 'undefined') {
			return { ok: false, reason: 'no-browser-environment' };
		}

		if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
			return { ok: false, reason: 'prefers-reduced-motion' };
		}

		// Preserve the explicit poster mode used by graph-only verification.
		if (new URLSearchParams(window.location.search).get('hero') === 'off') {
			return { ok: false, reason: 'query-hero-off' };
		}

		const cores = navigator.hardwareConcurrency ?? MIN_USEFUL_CORES + 1;
		if (cores <= MIN_USEFUL_CORES) {
			return { ok: false, reason: 'low-core-count' };
		}

		// Some browsers expose navigator.gpu but cannot supply an adapter.
		if (!(await hasWebGPUAdapter()) && !hasWebGL2()) {
			return { ok: false, reason: 'no-gpu-backend' };
		}

		return { ok: true, reason: 'ready' };
	} catch {
		return { ok: false, reason: 'capability-unavailable' };
	}
}
