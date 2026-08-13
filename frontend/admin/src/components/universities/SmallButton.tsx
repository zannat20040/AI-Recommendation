export function SmallButton({
  label,
  icon,
  onClick,
  disabled,
  className,
}: {
  label: string;
  icon?: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`inline-flex items-center gap-1 h-7 px-2.5 rounded-md text-[11.5px] font-semibold font-sans cursor-pointer ${
        disabled ? "opacity-50" : "opacity-100"
      } ${className ?? ""}`}
    >
      {icon}
      {label}
    </button>
  );
}
