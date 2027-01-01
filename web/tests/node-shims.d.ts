declare const Buffer: {
  from(input: string, encoding?: string): { toString(encoding?: string): string };
};

declare const process: {
  env: Record<string, string | undefined>;
  cwd(): string;
  platform: string;
};

declare module "node:assert/strict" {
  export function equal<T>(actual: unknown, expected: T, message?: string | Error): asserts actual is T;
  export function notEqual(actual: unknown, expected: unknown, message?: string | Error): void;
  export function strictEqual<T>(actual: unknown, expected: T, message?: string | Error): asserts actual is T;
  export function deepEqual(actual: unknown, expected: unknown, message?: string | Error): void;
  export function match(value: string, regexp: RegExp, message?: string | Error): void;
  export function ok(value: unknown, message?: string | Error): asserts value;
  export function throws(fn: () => unknown, error?: unknown, message?: string | Error): void;
  export function rejects(fn: (() => Promise<unknown>) | Promise<unknown>, error?: unknown, message?: string | Error): Promise<void>;
  const assert: {
    equal: typeof equal;
    notEqual: typeof notEqual;
    strictEqual: typeof strictEqual;
    deepEqual: typeof deepEqual;
    match: typeof match;
    ok: typeof ok;
    throws: typeof throws;
    rejects: typeof rejects;
  };
  export default assert;
}

declare module "node:test" {
  export function describe(name: string, fn: () => void | Promise<void>): void;
  export function it(name: string, fn: () => void | Promise<void>): void;
  export function test(name: string, fn: () => void | Promise<void>): void;
  export default test;
}

declare module "node:fs/promises" {
  export function readFile(path: string, encoding: "utf8" | "utf-8"): Promise<string>;
}
