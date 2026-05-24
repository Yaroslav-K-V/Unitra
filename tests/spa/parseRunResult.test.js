import { describe, it, expect } from "vitest";
import { parseRunResult } from "./_load.mjs";

describe("parseRunResult", () => {
  it("returns a single synthetic pass entry when there is no parseable output", () => {
    const r = parseRunResult({ output: "", returncode: 0, coverage: "" });
    expect(r.tests).toHaveLength(1);
    expect(r.tests[0]).toMatchObject({ name: "pytest", status: "pass" });
    expect(r.msg).toMatch(/pytest completed/);
    expect(r.meta.returncode).toBe("0");
    expect(r.meta.coverage).toBe("—");
  });

  it("returns a synthetic fail entry on non-zero returncode with no parseable output", () => {
    const r = parseRunResult({ output: "something went wrong", returncode: 2 });
    expect(r.tests[0].status).toBe("fail");
    expect(r.tests[0].msg).toContain("something went wrong");
    expect(r.msg).toMatch(/pytest exited 2/);
  });

  it("extracts per-test PASSED/FAILED lines (verbose mode)", () => {
    const out = [
      "tests/test_charge.py::test_basic PASSED                [ 25%]",
      "tests/test_charge.py::test_refund FAILED               [ 50%]",
      "tests/test_charge.py::test_zero  PASSED                [ 75%]",
      "tests/test_charge.py::test_skip  SKIPPED               [100%]",
      "",
      "=================== 2 passed, 1 failed, 1 skipped in 0.12s ===================",
    ].join("\n");
    const r = parseRunResult({ output: out, returncode: 1, coverage: "78%" });
    expect(r.tests).toHaveLength(4);
    expect(r.tests.find(t => t.name === "test_basic").status).toBe("pass");
    expect(r.tests.find(t => t.name === "test_refund").status).toBe("fail");
    expect(r.tests.find(t => t.name === "test_skip").status).toBe("pass"); // SKIPPED counts as non-fail
    expect(r.msg).toMatch(/2 passed, 1 failed/);
    expect(r.meta.coverage).toBe("78%");
  });

  it("attaches the short summary failure message to the corresponding test", () => {
    const out = [
      "tests/test_x.py::test_a PASSED   [ 50%]",
      "tests/test_x.py::test_b FAILED   [100%]",
      "================== short test summary info ==================",
      "FAILED tests/test_x.py::test_b - AssertionError: 1 != 2",
      "==================== 1 passed, 1 failed in 0.03s ====================",
    ].join("\n");
    const r = parseRunResult({ output: out, returncode: 1 });
    const failed = r.tests.find(t => t.name === "test_b");
    expect(failed.msg).toBe("AssertionError: 1 != 2");
  });

  it("parses the === FAILURES === block when short summary isn't present", () => {
    const out = [
      "tests/test_y.py::test_div FAILED   [100%]",
      "",
      "=================================== FAILURES ===================================",
      "________________________________ test_div _________________________________",
      "",
      "    def test_div():",
      ">       assert divide(10, 0) == 0",
      "E       ZeroDivisionError: division by zero",
      "",
      "tests/test_y.py:7: ZeroDivisionError",
      "============================ 1 failed in 0.01s ============================",
    ].join("\n");
    const r = parseRunResult({ output: out, returncode: 1 });
    const failed = r.tests.find(t => t.name === "test_div");
    expect(failed).toBeDefined();
    expect(failed.msg).toContain("ZeroDivisionError");
  });

  it("falls back to last 400 chars of output when nothing parseable", () => {
    const out = "garbage output that doesn't match any pattern".repeat(20);
    const r = parseRunResult({ output: out, returncode: 1 });
    expect(r.tests).toHaveLength(1);
    expect(r.tests[0].msg.length).toBeLessThanOrEqual(400);
  });

  it("gracefully handles null/undefined input", () => {
    const r = parseRunResult({});
    expect(r.tests).toHaveLength(1);
    expect(r.meta.coverage).toBe("—");
  });

  it("includes coverage in meta when present", () => {
    const r = parseRunResult({ output: "tests/t.py::x PASSED [100%]", returncode: 0, coverage: "94%" });
    expect(r.meta.coverage).toBe("94%");
  });
});
