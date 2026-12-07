import { expect, it } from "vitest";
import { blobCid } from "./cid";

it("gives a blob the CID the reference PDS gives it", async () => {
  expect(await blobCid(new TextEncoder().encode("atelier\n"))).toBe(
    "bafkreienxwzmorrpz2v74nvhg62e2vu7iell37wsbjyfagiy3nvwwsvyay",
  );
});
