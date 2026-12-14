// One pending selection per Specialist. A duplicate consumer shares the result
// (returning null instead would make manual refresh clear the session).
export class SessionReads {
  private pending = new Map<string, {
    key: string; controller: AbortController; promise: Promise<any>;
  }>();

  request(scope: string, key: string, load: (signal: AbortSignal) => Promise<any>) {
    const previous = this.pending.get(scope);
    if (previous?.key === key) return previous.promise;
    previous?.controller.abort();
    const controller = new AbortController();
    const promise = load(controller.signal).finally(() => {
      if (this.pending.get(scope)?.controller === controller) this.pending.delete(scope);
    });
    this.pending.set(scope, {key, controller, promise});
    return promise;
  }

  cancel() {
    for (const read of this.pending.values()) read.controller.abort();
    this.pending.clear();
  }
}
