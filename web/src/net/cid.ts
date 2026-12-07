import { cidForRawBytes } from "@atproto/lex";

/** The CID a PDS gives these bytes as a blob: CIDv1, raw codec, sha-256, base32. The record key
 * of a run is the CID of its bundle.json, so the app needs it before uploading. */
export async function blobCid(data: Uint8Array): Promise<string> {
  return (await cidForRawBytes(data)).toString();
}
