import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

/**
 * Merge conditional class names and resolve conflicting Tailwind utility classes.
 *
 * @param {ClassValue[]} inputs - Class values, arrays, or conditional class maps.
 * @returns {string} Deduplicated class string safe for React ``className`` props.
 */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
