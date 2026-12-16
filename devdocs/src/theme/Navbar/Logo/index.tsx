// The marketing site's wordmark: the boxed D, "Dossier" in ink and "MD" in teal, with a
// quiet "Docs" after it so readers know which site they are on.
import type { ReactNode } from "react";
import Link from "@docusaurus/Link";
import useBaseUrl from "@docusaurus/useBaseUrl";

export default function NavbarLogo(): ReactNode {
  return (
    <Link to="/" className="navbar__brand dm-wordmark" aria-label="DossierMD documentation home">
      <img className="navbar__logo" src={useBaseUrl("/img/logo.svg")} alt="" width={34} height={34} />
      <span className="dm-wordmark__name">
        Dossier<span className="dm-wordmark__md">MD</span>
      </span>
      <span className="dm-wordmark__docs">Docs</span>
    </Link>
  );
}
