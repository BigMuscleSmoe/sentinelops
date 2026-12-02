// Rendering for the tests: React's own act() and createRoot on jsdom, no
// testing library.

import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

export interface Mounted {
  container: HTMLElement;
  rerender: (node: ReactNode) => Promise<void>;
  unmount: () => Promise<void>;
}

export async function mount(node: ReactNode): Promise<Mounted> {
  const container = document.createElement("div");
  document.body.append(container);
  let root: Root | null = null;
  await act(async () => {
    root = createRoot(container);
    root.render(node);
  });
  return {
    container,
    rerender: (next) => act(async () => root!.render(next)),
    unmount: async () => {
      await act(async () => root!.unmount());
      container.remove();
    },
  };
}

export const click = (el: Element) => act(async () => (el as HTMLElement).click());

/** Let pending promises and React's updates settle. */
export const settle = () => act(async () => {});

/** Every button whose text matches, in document order. */
export const buttons = (root: ParentNode, text: RegExp): HTMLButtonElement[] =>
  [...root.querySelectorAll("button")].filter((b) => text.test(b.textContent ?? ""));
