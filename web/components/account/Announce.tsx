"use client";

/**
 * A message that replaces what the rider was just using (a form, a button). It takes focus when
 * it appears, so a keyboard or screen-reader user lands on the news instead of at the top of the
 * page, and hears it read (web spec section 6).
 */
import { type ReactNode, useEffect, useRef } from "react";

export function Announce({
  role,
  className,
  children,
}: {
  role?: "status" | "alert";
  className?: string;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => ref.current?.focus(), []);
  return (
    <div ref={ref} tabIndex={-1} role={role} className={className}>
      {children}
    </div>
  );
}
