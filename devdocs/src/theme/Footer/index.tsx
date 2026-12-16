// The marketing site's footer: a light band with the wordmark and a one-line description on
// the left and link columns beside it. The columns come from `themeConfig.footer.links`.
import type { ReactNode } from "react";
import Link from "@docusaurus/Link";
import useBaseUrl from "@docusaurus/useBaseUrl";
import { useThemeConfig } from "@docusaurus/theme-common";
import styles from "./styles.module.css";

type FooterLink = { label: string; to?: string; href?: string };
type FooterColumn = { title: string; items: FooterLink[] };

export default function Footer(): ReactNode {
  const { footer } = useThemeConfig() as { footer?: { links?: FooterColumn[]; copyright?: string } };
  const logo = useBaseUrl("/img/logo.svg");
  if (!footer) return null;
  return (
    <footer className={styles.footer}>
      <div className={styles.inner}>
        <div className={styles.columns}>
          <div className={styles.brand}>
            <div className={styles.wordmark}>
              <img src={logo} alt="" width={34} height={34} />
              <span>
                Dossier<span className={styles.md}>MD</span>
              </span>
            </div>
            <p>
              Technical documentation for running DossierMD, checking how it protects health data,
              and helping to build it.
            </p>
          </div>
          {(footer.links ?? []).map((column) => (
            <div key={column.title} className={styles.column}>
              <p className={styles.title}>{column.title}</p>
              {column.items.map((item) => (
                <Link key={item.label} className={styles.link} {...(item.href ? { href: item.href } : { to: item.to })}>
                  {item.label}
                </Link>
              ))}
            </div>
          ))}
        </div>
        <div className={styles.bottom}>
          <span>{footer.copyright}</span>
          <span>Source available. Every page links to the code it describes.</span>
        </div>
      </div>
    </footer>
  );
}
