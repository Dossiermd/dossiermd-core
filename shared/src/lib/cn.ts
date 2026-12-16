import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

/**
 * Merge conditional class names, resolving Tailwind conflicts. The one canonical `cn`
 * for the shared UI primitives. (web keeps its own identical copy in web/src/lib/utils.ts
 * alongside its app-only formatters; both are the trivial twMerge(clsx(...)) wrapper.)
 */
export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}
