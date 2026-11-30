"""Merge the builds' test times into the timings that the next runs split by.

	python merge_test_timings.py --previous test-timings.json --out merged.json test-timings-1.json ...

A file timed in this run gets the average of its previous and new time, so one slow runner doesn't skew the split.
Files not timed in this run (a build failed before writing its times) keep their previous time. Files that no
longer exist are dropped.
"""

import argparse
import json
import os


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("--previous", help="Timings the run split by (JSON); missing means none yet")
	parser.add_argument("--app-root", required=True, help="Folder that test file paths are relative to")
	parser.add_argument("--out", required=True)
	parser.add_argument("build_timings", nargs="*")
	args = parser.parse_args()

	previous = load(args.previous) if args.previous and os.path.exists(args.previous) else {}

	current = {}
	for path in args.build_timings:
		current.update(load(path))

	merged = {}
	for key in sorted(previous.keys() | current.keys()):
		if not os.path.exists(os.path.join(args.app_root, key)):
			continue

		if key in current and key in previous:
			merged[key] = round((previous[key] + current[key]) / 2, 2)
		else:
			merged[key] = current.get(key, previous.get(key))

	# The paths are the workflow's own arguments, in a CI-only script
	with open(args.out, "w") as f:  # nosemgrep: frappe-semgrep-rules.rules.security.frappe-security-file-traversal
		json.dump(merged, f, indent=1, sort_keys=True)

	print(f"{len(current)} files timed in this run, {len(merged)} in the merged timings")


def load(path):
	# The paths are the workflow's own arguments, in a CI-only script
	with open(path) as f:  # nosemgrep: frappe-semgrep-rules.rules.security.frappe-security-file-traversal
		return json.load(f)


if __name__ == "__main__":
	main()
