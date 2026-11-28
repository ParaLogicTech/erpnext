# Test records shared by most tests. before_tests makes and commits them once per site, so a test class's
# rollback can't remove records that later classes use
global_test_dependencies = ["User", "Company", "Item", "Customer", "Supplier", "Location", "Employee"]
