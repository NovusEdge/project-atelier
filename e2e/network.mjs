// A PLC directory and a reference PDS in this process, with a publisher and a node account, for
// the end-to-end test and for trying the publish flow by hand. Prints one line that starts with
// ATELIER_NET and holds their addresses as JSON, then runs until it is stopped.
import { TestNetworkNoAppView } from "@atproto/dev-env";

const PASSWORD = "e2e-password";
const net = await TestNetworkNoAppView.create({});

async function account(handle) {
  const response = await fetch(`${net.pds.url}/xrpc/com.atproto.server.createAccount`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ handle, email: `${handle}@example.com`, password: PASSWORD }),
  });
  if (!response.ok) throw new Error(`createAccount ${handle}: ${response.status} ${await response.text()}`);
  const { did } = await response.json();
  return { handle, did, password: PASSWORD };
}

const info = { pds: net.pds.url, plc: net.plc.url, publisher: await account("alice.test"), node: await account("node.test") };
console.log(`ATELIER_NET ${JSON.stringify(info)}`);

const stop = async () => {
  await net.close();
  process.exit(0);
};
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
