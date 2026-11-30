import type { ReactElement } from "react";

// Original mark O1, drawn for this repository: a document with a check cut out of it plus a four-point sparkle. Repo-owned, no third-party licence notice. Not a Fluent icon and not part of icons.tsx.
export const LOGO_PATH = "M5 2.5H10.5L14 6V16.5A1.5 1.5 0 0 1 12.5 18H5A1.5 1.5 0 0 1 3.5 16.5V4A1.5 1.5 0 0 1 5 2.5ZM5.9 11.7 6.9 10.7 8.2 12 11.1 9.1 12.1 10.1 8.2 14ZM16 1.2C16.25 3 17 3.75 18.8 4 17 4.25 16.25 5 16 6.8 15.75 5 15 4.25 13.2 4 15 3.75 15.75 3 16 1.2Z";

export function Logo(): ReactElement {
  return (
    <span className="logo" aria-hidden="true">
      <svg viewBox="0 0 20 20" width="20" height="20" fill="currentColor" fillRule="evenodd" aria-hidden="true" focusable="false">
        <path d={LOGO_PATH} />
      </svg>
    </span>
  );
}
