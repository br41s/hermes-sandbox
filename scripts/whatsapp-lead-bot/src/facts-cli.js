/**
 * Prints the facts block for a feed JSON file, for the Dograh simulator:
 *
 *   node src/facts-cli.js src/fixtures/shoroban-knowledge.json [--pricing]
 *
 * No snapshot, no fetchedAt: the date comes from the feed's generated_at when
 * it has one. Anything but a readable feed JSON is a usage error (2).
 */

import { readFileSync } from "node:fs";
import { renderFacts } from "./facts.js";

const USAGE = "uso: node src/facts-cli.js <feed.json> [--pricing]";
const args = process.argv.slice(2);
const files = args.filter((arg) => !arg.startsWith("--"));
const unknown = args.filter((arg) => arg.startsWith("--") && arg !== "--pricing");

if (files.length !== 1 || unknown.length) {
  console.error(USAGE);
  process.exit(2);
}

let feed;
try {
  feed = JSON.parse(readFileSync(files[0], "utf8"));
} catch (err) {
  console.error(`facts: cannot read ${files[0]}: ${err.message}`);
  console.error(USAGE);
  process.exit(2);
}

process.stdout.write(`${renderFacts(feed, { answersPricing: args.includes("--pricing") })}\n`);
