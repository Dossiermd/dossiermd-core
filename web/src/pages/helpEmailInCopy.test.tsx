import { cleanup, render } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { HelpCenterView, HelpChromeProvider } from "@dossiermd/shared/help";
import { EMAIL_IN_SETUP_OFF_NOTE, trustedSenderExplanation } from "@/lib/inbox";
import { articles } from "../../../shared/src/help/content/records-documents";

afterEach(cleanup);

function renderHelp() {
  return render(
    <MemoryRouter initialEntries={["/help/email-in"]}>
      <HelpChromeProvider value={{ isAuthenticated: true, appBaseUrl: "" }}>
        <Routes><Route path="/help/:slug" element={<HelpCenterView />} /></Routes>
      </HelpChromeProvider>
    </MemoryRouter>,
  );
}

describe("Email-in help", () => {
  it("keeps every visible article block identical to the native help twins", () => {
    const article = articles.find((item) => item.slug === "email-in")!;
    const { container } = render(<MemoryRouter><article.Body /></MemoryRouter>);
    const blocks = [...container.querySelectorAll("p, h2")]
      .map((block) => (block.textContent ?? "").replace(/\s+/g, " ").trim());
    for (const file of [
      "../../../android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt",
      "../../../ios/DossierMD/Help/HelpContent.swift",
    ]) {
      const source = readFileSync(new URL(file, import.meta.url), "utf8");
      const native = source.split(/HelpArticle\(/).find((part) =>
        /slug\s*[=:]\s*"([^"\\]+)"/.exec(part)?.[1] === "email-in")!;
      // Native action buttons replace web's inline links; compare the visible prose in order.
      const body = native.split(/body\s*[=:]/)[1].replace(/(?:Block)?\.Action\([^\n]*\),?/g, "");
      const strings = [...body.matchAll(/"(?:[^"\\]|\\.)*"(?:\s*\+\s*"(?:[^"\\]|\\.)*")*/g)]
        .map((match) => [...match[0].matchAll(/"(?:[^"\\]|\\.)*"/g)]
          .map((literal) => JSON.parse(literal[0]) as string).join(""));
      expect(strings, file).toEqual(blocks);
      expect(native, file).toContain(`"${article.title}"`);
      expect(native, file).toContain(`"${article.summary}"`);
    }
  });

  it("explains consent and Not now before copying or forwarding", () => {
    renderHelp();
    const text = document.body.textContent ?? "";
    const review = "Review the current email-processing policy, including where emails are processed and how long the provider keeps them.";
    const agree = "Choose Agree and turn on Email-in, or Not now to leave setup without changing anything.";
    const copy = "Copy your new forwarding address and update any forwarding rules to use it.";
    for (const step of [review, agree, copy]) expect(text).toContain(step);
    expect(text.indexOf(review)).toBeLessThan(text.indexOf(agree));
    expect(text.indexOf(agree)).toBeLessThan(text.indexOf(copy));
    expect(text.indexOf(copy)).toBeLessThan(text.indexOf("Forward something"));
  });

  it("renders all four setup and sender explanations without promising immediate processing", () => {
    renderHelp();
    const text = document.body.textContent ?? "";
    for (const explanation of [
      EMAIL_IN_SETUP_OFF_NOTE,
      trustedSenderExplanation("own", false, "your sender address"),
      trustedSenderExplanation("own", true, ""),
      trustedSenderExplanation("accepted", false, ""),
    ]) expect(text).toContain(explanation);
    expect(text).toContain("This server doesn't check attachments for viruses. Only open files you were expecting.");
    expect(text).toContain("#private");
    expect(text).not.toContain("read straight away");
  });
});
