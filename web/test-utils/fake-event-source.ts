// A controllable EventSource for tests of the tab's committed-event manager.
export class FakeEventSource {
  static instances: FakeEventSource[] = [];
  closed = false;
  // fallow-ignore-next-line unused-class-member -- read through the stubbed global EventSource.
  readyState = 0;
  private handlers = new Map<string, ((event: Event) => void)[]>();
  constructor(readonly url: string) { FakeEventSource.instances.push(this); }
  static latest(): FakeEventSource { return FakeEventSource.instances.at(-1)!; }
  // fallow-ignore-next-line unused-class-member -- called through the stubbed global EventSource.
  addEventListener(name: string, handler: (event: Event) => void) { this.handlers.set(name, [...(this.handlers.get(name) ?? []), handler]); }
  // fallow-ignore-next-line unused-class-member -- called through the stubbed global EventSource.
  close() { this.closed = true; }
  emit(name: string, data: unknown) { for (const handler of this.handlers.get(name) ?? []) handler(new MessageEvent(name, { data: JSON.stringify(data) })); }
}

let changes = 0;

/** A product-event-v1 change with a unique change id. */
export function committedChange(scope: string, offset: number, fields: Record<string, unknown> = {}) {
  return {
    schema_version: 1, change_id: `test-change-${++changes}`, scope, offset, entity_type: "fixture", entity_id: "fixture",
    version: offset, previous_version: offset > 1 ? offset - 1 : null, changes: ["status"], invalidates: ["fixture"],
    payload: {}, published_at: "2026-11-15T12:00:00Z", ...fields,
  };
}
