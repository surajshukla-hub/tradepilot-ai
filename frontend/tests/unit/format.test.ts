import { describe, expect, it } from "vitest";
import { query } from "../../src/api/client";
import { country, date, lines, list, money, num, words } from "../../src/api/format";

describe("format", () => {
  it("keeps exact decimal text", () => {
    expect(num("1234567.891")).toBe("1,234,567.891");
    expect(num("12345678901234567890.12")).toBe("12,345,678,901,234,567,890.12");
    expect(num("0")).toBe("0");
  });
  it("never shows an unknown amount as zero", () => {
    for (const v of [null, undefined, ""]) { expect(num(v)).toBe("Unknown"); expect(money(v, "EUR")).toBe("Unknown"); }
    expect(money("0", "EUR")).toBe("0 EUR");
  });
  it("formats plain dates without shifting them across timezones", () => { expect(date("2026-12-01")).toBe("1 Dec 2026"); expect(date(null)).toBe("Not set"); });
  it("handles words, lists and countries", () => {
    expect(words("quote-received")).toBe("Quote received"); expect(words(null)).toBe("Unknown");
    expect(lines("a, b\n\n c ")).toEqual(["a", "b", "c"]); expect(list([])).toBe("None");
    expect(country("HU")).toBe("Hungary"); expect(country("unknown")).toBe("Unknown");
  });
});
describe("query", () => {
  it("drops empty filters and repeats lists", () => { expect(query({ a: "", b: undefined, c: 0, d: ["x", "y"], e: false, q: "a&b" })).toBe("?c=0&d=x&d=y&q=a%26b"); });
});
