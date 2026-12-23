import { describe, expect, it } from "vitest";

import { passwordProblem, validEmail } from "./account";

// The same cases as backend/tests/test_auth_checks.py, so the two copies of the rules agree.
describe("passwordProblem", () => {
  it.each([
    "",
    "short",
    "        ",
    "aaaaaaaaaa",
    "password",
    "Password123",
    "password@1",
    "12345678",
    "98765 00001",
    "owner@example.com",
    "Owner@Example.com",
    "x".repeat(201),
  ])("refuses %j", (password) => {
    expect(passwordProblem(password, "owner@example.com")).toMatch(/\.$/);
  });

  it.each(["correct horse", "पासवर्ड मेरा", "Tr0ub4dor", "long words ".repeat(18)])("accepts %j", (password) => {
    expect(passwordProblem(password, "owner@example.com")).toBeNull();
  });
});

describe("validEmail", () => {
  it.each(["a.b+test@mail.example.co.in", "o'neil@example.com", " X_1@Example.com "])("accepts %j", (email) => {
    expect(validEmail(email)).toBe(true);
  });

  it.each([
    "plain",
    "a@b",
    "a b@example.com",
    "a@example..com",
    "a@example.com.",
    ".a@example.com",
    "a@-example.com",
    "a,b@example.com",
    "<a@example.com>",
  ])("refuses %j", (email) => {
    expect(validEmail(email)).toBe(false);
  });
});
