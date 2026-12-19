# SPDX-License-Identifier: AGPL-3.0-or-later
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.
#
#    Copyright 2026 (c) o6 Automation GmbH (Author: Daniel Opitz)

"""Add selected configurations to a named counter run without replacing evidence."""

from contextlib import closing

from common.bench_db import BenchDB, benchmark_scope
from subscription.options import cases
from subscription import strategy


def saved_cases(store):
    """Keep explicit batches so adding one observer does not expand older batches."""
    requested = store.stored_metadata.get("requested_cases")
    if requested is not None:
        return requested
    return cases(*store.get_config(store.suite))


def amended_plan(database, store):
    uniform, axes = store.get_config(store.suite)
    uniform = {**strategy.DEFAULTS, **uniform}
    previous = saved_cases(store)
    # A numeric sweep resumes the same workload at every allocation, even
    # when the editable configuration has since been prepared for another run.
    if isinstance(axes.get("server_cores", ["auto"])[0], int):
        return uniform, previous
    with benchmark_scope(None), closing(BenchDB(database, store.suite)) as current:
        current_uniform, current_varying = current.get_config(store.suite)
    current_uniform = {**strategy.DEFAULTS, **current_uniform}
    additions = [case for case in cases(uniform, current_varying) if case not in previous]
    maximum = max(uniform["items_max"], current_uniform["items_max"])
    if additions or maximum > uniform["items_max"]:
        if any(current_uniform[key] != value for key, value in uniform.items() if key != "items_max"):
            raise ValueError("Amend keeps uniform settings other than items_max; restore those settings or use a new run")
    return {**uniform, "items_max": maximum}, previous + additions
