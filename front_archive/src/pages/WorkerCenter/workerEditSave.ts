type Values = Record<string, unknown>;
const profileFields = ['worker_name', 'worker_type', 'persona_prompt', 'is_saved', 'docker_image_id'] as const;
const documentFields = { tool_notes: 'TOOLS.md', experience_pack: 'MEMORY.md' } as const;

// Ant Form.validateFields only returns mounted fields. Callers pass
// getFieldsValue(true), and this builder writes only changed, loaded values.
export function workerEditChanges(values: Values, baseline: Values, creating: boolean) {
  const profile: Values = {};
  for (const key of profileFields) {
    if (!(key in values)) continue;
    const normalize = (value: unknown) => key === 'is_saved' ? Boolean(value) : String(value ?? '');
    if (creating || normalize(values[key]) !== normalize(baseline[key])) {
      profile[key] = normalize(values[key]);
    }
  }
  const documents = Object.entries(documentFields).flatMap(([field, path]) => {
    if (!(field in values) || !(field in baseline)) return [];
    const content = String(values[field] ?? '');
    return content !== String(baseline[field] ?? '') ? [{ field, path, content }] : [];
  });
  return { profile, documents };
}
