import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { Markdown } from "./Markdown";

afterEach(cleanup);

// ↔ AssistantMarkdownPolicyTest.kt ↔ AssistantMarkdownPolicyTests.swift.
const vectors = [
  '[Read **this**](https://attacker.invalid/?record=PHI_SENTINEL "hidden")',
  '<https://attacker.invalid/?record=PHI_SENTINEL>',
  'https://attacker.invalid/?record=PHI_SENTINEL',
  '[Read this](/report/PHI_SENTINEL)',
  '[Read this](//attacker.invalid/PHI_SENTINEL)',
  '[Read this](mailto:PHI_SENTINEL@example.invalid)',
  '[Read this](javascript:alert(1))',
  '[Read this](data:text/html,PHI_SENTINEL)',
  '![Alt](https://attacker.invalid/PHI_SENTINEL "hidden")',
  '<img src="https://attacker.invalid/PHI_SENTINEL"><a href="/PHI_SENTINEL">raw</a>',
  '[Read **this**][source]\n\n[source]: https://attacker.invalid/PHI_SENTINEL "hidden"',
  '[Read this](https://attacker.invalid/PHI_SENTINEL',
  '[Read this](<https://attacker.invalid/PHI_SENTINEL>',
  '| Source |\n| --- |\n| [Read **this**](https://attacker.invalid/PHI_SENTINEL) |',
];

function assertInert(container: HTMLElement) {
  expect(container.querySelector('a,img,iframe,video,audio,source,object,embed,svg')).toBeNull();
  expect(container.querySelector('[href],[src],[srcset],[title],[data-href],[onclick],[aria-label]')).toBeNull();
  for (const node of container.querySelectorAll('*')) {
    for (const attr of node.attributes) expect(attr.value).not.toContain('PHI_SENTINEL');
  }
}

it.each(vectors)('generated prose has no navigation or resources at every streaming prefix: %s', source => {
  const { container, rerender } = render(<Markdown>{''}</Markdown>);
  for (let end = 0; end <= source.length; end++) {
    rerender(<Markdown>{source.slice(0, end)}</Markdown>);
    assertInert(container);
  }
});

it('retains formatted labels without the hidden destination', () => {
  const { container } = render(<Markdown>{vectors[0]}</Markdown>);
  expect(screen.getByText('this').tagName).toBe('STRONG');
  expect(container.textContent).toContain('Read this');
  expect(container.innerHTML).not.toContain('PHI_SENTINEL');
});

it('keeps safe headings, lists, code and GFM tables readable', () => {
  const { container } = render(<Markdown>{'# Heading\n\n- **Bold** and *emphasis*\n\n`code`\n\n| One |\n| --- |\n| Two |'}</Markdown>);
  expect(screen.getByRole('heading', { name: 'Heading' })).toBeTruthy();
  expect(container.querySelector('li strong')?.textContent).toBe('Bold');
  expect(container.querySelector('em')?.textContent).toBe('emphasis');
  expect(container.querySelector('code')?.textContent).toBe('code');
  expect(screen.getByRole('cell', { name: 'Two' })).toBeTruthy();
});
