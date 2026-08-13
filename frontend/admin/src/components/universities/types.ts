export type RunFn = (
  label: string,
  action: () => Promise<unknown>,
  options?: { removesEntity?: boolean },
) => Promise<void>;
