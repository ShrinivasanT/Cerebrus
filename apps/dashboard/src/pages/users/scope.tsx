import type { DepartmentOut, RoleOut } from "../../api/types";

/** Role and department selects shared by the two policy pages ("" means everyone). */
export function ScopeSelects({
  roles,
  departments,
  roleId,
  departmentId,
  onRole,
  onDepartment,
}: {
  roles: RoleOut[];
  departments: DepartmentOut[];
  roleId: string;
  departmentId: string;
  onRole: (id: string) => void;
  onDepartment: (id: string) => void;
}) {
  return (
    <>
      <label>
        Role
        <select value={roleId} onChange={(e) => onRole(e.target.value)}>
          <option value="">Any role</option>
          {roles.map((r) => (
            <option key={r.id} value={r.id}>
              {r.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        Department
        <select value={departmentId} onChange={(e) => onDepartment(e.target.value)}>
          <option value="">Any department</option>
          {departments.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
      </label>
    </>
  );
}
