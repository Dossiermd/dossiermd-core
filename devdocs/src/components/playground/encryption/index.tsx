import { useState } from "react";
import { Lab } from "../kit";
import { Bench } from "./Bench";

/**
 * The encryption lab: the server's key hierarchy and field envelope rebuilt with Web Crypto
 * (see envelope.ts for the formats and tests/test_devdocs_playground_envelope.py for the
 * cross-check with the Python code), plus experiments that try to break it.
 */
export default function EncryptionLab() {
  const [run, setRun] = useState(0);
  return (
    <Lab
      title="Encryption lab"
      summary="Build the key hierarchy with real AES-256-GCM in your browser, then try to break it: move a ciphertext, change a byte, rotate the keys."
      onReset={() => setRun((r) => r + 1)}
    >
      {() => <Bench key={run} />}
    </Lab>
  );
}
