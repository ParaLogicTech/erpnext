"""Run one build's share of the tests, split by how long each test file took in earlier runs.

frappe's `run-parallel-tests` cuts the test files, in order, into slices with about the same number of tests, so
slow files pile up in one build. This runner cuts the same ordered list where the slices take about the same time,
and records this run's times for the next runs. The files stay in order, as some tests still depend on what earlier
files in their build left behind: regrouping the files would make those tests fail.

Run from the bench's sites folder:
	../env/bin/python run_parallel_tests.py --site test_site --build-number 1 --total-builds 5 \
		--timings test-timings.json --timings-out test-timings-1.json [--with-coverage]
"""

import argparse
import json
import os
import statistics
import time

from frappe.coverage import CodeCoverage
from frappe.parallel_test_runner import ParallelTestRunner, get_all_tests
from traceback_with_variables import activate_by_import  # same tracebacks as bench run-parallel-tests


class TimedParallelTestRunner(ParallelTestRunner):
	def __init__(self, app, site, build_number, total_builds, timings, timings_out):
		self.timings = timings
		self.timings_out = timings_out
		self.file_times = {}
		super().__init__(app, site=site, build_number=build_number, total_builds=total_builds)

	def get_test_file_list(self):
		test_list = get_all_tests(self.app)
		weights = self.get_weights(test_list)
		return split_by_time(test_list, weights, self.total_builds)[self.build_number - 1]

	def get_weights(self, test_list):
		"""Recorded seconds per file. Files without a recorded time are estimated from their number of tests."""
		keys = [self.get_file_key(file_info) for file_info in test_list]
		counts = [self.get_test_weight(file_info) for file_info in test_list]

		known = [
			(self.timings[key], count)
			for key, count in zip(keys, counts, strict=True)
			if key in self.timings and count
		]
		seconds_per_test = statistics.median(seconds / count for seconds, count in known) if known else 1

		return [self.timings.get(key, count * seconds_per_test) for key, count in zip(keys, counts, strict=True)]

	def run_tests_for_file(self, file_info):
		start = time.monotonic()
		super().run_tests_for_file(file_info)
		self.file_times[self.get_file_key(file_info)] = round(time.monotonic() - start, 2)

	def print_result(self):
		# Written first: print_result exits when a test failed, and the times are still useful then
		# The path is the workflow's own argument, in a CI-only script
		with open(self.timings_out, "w") as f:  # nosemgrep: frappe-semgrep-rules.rules.security.frappe-security-file-traversal
			json.dump(self.file_times, f, indent=1, sort_keys=True)

		super().print_result()

	def get_file_key(self, file_info):
		path, filename = file_info
		return os.path.relpath(os.path.join(path, filename), self.get_app_root())

	def get_app_root(self):
		import frappe

		return os.path.dirname(frappe.get_app_path(self.app))


def split_by_time(work, weights, chunk_count):
	"""Cut the files, in order, into `chunk_count` slices so that the slowest slice takes as little time as possible."""

	def cut(limit):
		chunks = [[]]
		chunk_weight = 0
		for task, weight in zip(work, weights, strict=True):
			if chunks[-1] and chunk_weight + weight > limit:
				chunks.append([])
				chunk_weight = 0
			chunks[-1].append(task)
			chunk_weight += weight
		return chunks

	# The smallest time limit per slice that still fits the files in `chunk_count` slices
	low, high = max(weights, default=0), sum(weights)
	while high - low > 0.01:
		limit = (low + high) / 2
		if len(cut(limit)) <= chunk_count:
			high = limit
		else:
			low = limit

	chunks = cut(high)
	return chunks + [[] for _ in range(chunk_count - len(chunks))]


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("--app", default="erpnext")
	parser.add_argument("--site", required=True)
	parser.add_argument("--build-number", type=int, required=True)
	parser.add_argument("--total-builds", type=int, required=True)
	parser.add_argument("--timings", help="Recorded times from earlier runs (JSON); missing means none yet")
	parser.add_argument("--timings-out", required=True, help="Where to write this build's times (JSON)")
	parser.add_argument("--with-coverage", action="store_true")
	args = parser.parse_args()

	timings = {}
	if args.timings and os.path.exists(args.timings):
		# The path is the workflow's own argument, in a CI-only script
		with open(args.timings) as f:  # nosemgrep: frappe-semgrep-rules.rules.security.frappe-security-file-traversal
			timings = json.load(f)

	with CodeCoverage(args.with_coverage, args.app):
		TimedParallelTestRunner(
			args.app,
			site=args.site,
			build_number=args.build_number,
			total_builds=args.total_builds,
			timings=timings,
			timings_out=args.timings_out,
		).setup_and_run()


if __name__ == "__main__":
	main()
