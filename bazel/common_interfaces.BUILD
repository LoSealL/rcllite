# BUILD file used INSIDE the ros2/common_interfaces repository fetched via
# new_git_repository (see MODULE.bazel).  Exports the official interface
# definition files; python/pyrcllite/_types.py is generated from them by
# //tests:py_types_update.

package(default_visibility = ["//visibility:public"])

# Every package, so adding a type touches only //python/pyrcllite:types_sources.
exports_files(glob(["*/msg/*.msg"]))
