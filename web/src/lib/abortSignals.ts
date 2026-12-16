/** Combine cancellation for one operation without requiring AbortSignal.any.
 * Listeners belong to the operation and are released on success, failure or cancellation. */
export async function withAbortSignals<T>(signals: readonly AbortSignal[], run: (signal: AbortSignal) => T | Promise<T>): Promise<T> {
  const controller = new AbortController();
  const cleanup = signals.map(signal => {
    const abort = () => controller.abort(signal.reason);
    if (signal.aborted) abort();
    else signal.addEventListener("abort", abort, { once: true });
    return () => signal.removeEventListener("abort", abort);
  });
  try {
    controller.signal.throwIfAborted();
    const result = await run(controller.signal);
    controller.signal.throwIfAborted();
    return result;
  } finally {
    for (const remove of cleanup) remove();
  }
}
