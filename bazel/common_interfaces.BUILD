# BUILD file used INSIDE the ros2/common_interfaces repository fetched via
# new_git_repository (see MODULE.bazel).  Exports the official interface
# definition files; python/pyrcllite/_types.py is generated from them by
# //tests:py_types_update.

package(default_visibility = ["//visibility:public"])

exports_files(
    glob([
        "std_msgs/msg/*.msg",
        "geometry_msgs/msg/*.msg",
        "nav_msgs/msg/*.msg",
        "sensor_msgs/msg/*.msg",
    ]),
)
