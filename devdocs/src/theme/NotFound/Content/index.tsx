// Replaces the stock 404 text ("contact the owner of the site…") with directions: what
// happened, the search box, and the pages most people come for.
import type { ReactNode } from "react";
import clsx from "clsx";
import Link from "@docusaurus/Link";
import Heading from "@theme/Heading";
import styles from "./styles.module.css";

const START = [
  { to: "/", label: "Welcome" },
  { to: "/tutorials/run-locally", label: "Run DossierMD on your computer" },
  { to: "/explanation/security/encryption-model", label: "The encryption model" },
  { to: "/reference/configuration", label: "Configuration settings" },
  { to: "/reference/api/dossiermd-api", label: "HTTP API reference" },
  { to: "/adr", label: "Architecture decisions" },
];

export default function NotFoundContent({ className }: { className?: string }): ReactNode {
  return (
    <main className={clsx("container margin-vert--xl", styles.page, className)}>
      <Heading as="h1" className={styles.title}>
        This page doesn't exist
      </Heading>
      <p className={styles.lead}>
        The address may be mistyped, or the page may have moved. Search the docs with the box at
        the top of the page, or start from one of these:
      </p>
      <ul className={styles.links}>
        {START.map((item) => (
          <li key={item.to}>
            <Link to={item.to}>{item.label}</Link>
          </li>
        ))}
      </ul>
    </main>
  );
}
