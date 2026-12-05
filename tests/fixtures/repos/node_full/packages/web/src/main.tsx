// Fixture source file: read as text for its imports, never run.
import { createRoot } from "react-dom/client";
import type { FC } from "react";
import { App } from "@web/App";
import { helper } from "@shared/utils";
import api from "api";
import { readFileSync } from "node:fs";
import path from "path";

export async function page(name: string): Promise<FC> {
  const loaded = await import(`./pages/${name}.js`);
  return loaded.default;
}
