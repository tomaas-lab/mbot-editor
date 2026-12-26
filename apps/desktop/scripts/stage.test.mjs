import { describe, expect, test } from "bun:test";
import { checksum, digest } from "./artifacts.mjs";
import { UV_VERSION, sidecar, targets } from "./stage.mjs";

describe("desktop staging helpers", () => {
  test("sidecar resolves official uv release URLs for macOS and Linux", () => {
    const mac = sidecar("aarch64-apple-darwin");
    expect(mac.output).toBe("uv-aarch64-apple-darwin");
    expect(mac.url).toBe(
      `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-aarch64-apple-darwin.tar.gz`,
    );

    const linux = sidecar("x86_64-unknown-linux-gnu");
    expect(linux.output).toBe("uv-x86_64-unknown-linux-gnu");
  });

  test("sidecar rejects unsupported targets", () => {
    expect(() => sidecar("mips-unknown-linux-gnu")).toThrow(/Unsupported desktop target/);
  });

  test("targets defaults per host platform and honors explicit target override", () => {
    expect(targets({}, "darwin", "arm64")).toEqual([
      "aarch64-apple-darwin",
      "x86_64-apple-darwin",
    ]);
    expect(targets({}, "linux", "x64")).toEqual(["x86_64-unknown-linux-gnu"]);
    expect(targets({}, "linux", "arm64")).toEqual(["aarch64-unknown-linux-gnu"]);
    expect(targets({ MBOT_BUILD_TARGET: "x86_64-apple-darwin" }, "linux", "x64")).toEqual([
      "x86_64-apple-darwin",
    ]);
  });

  test("checksum parses sha256sum format and rejects malformed input", () => {
    const hash = digest(new TextEncoder().encode("mbot-editor"));
    expect(checksum(`${hash}  uv-x86_64-unknown-linux-gnu.tar.gz\n`)).toBe(hash);
    expect(() => checksum("not-a-hash")).toThrow(/Invalid SHA-256/);
  });
});
