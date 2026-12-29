"use client";

import { useId, useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

interface WornDateFormProps {
  today: string;
  submitLabel: string;
  pending: boolean;
  onSubmit: (date: string) => void;
  onCancel: () => void;
  size?: "sm" | "default";
  className?: string;
}

export function WornDateForm({
  today,
  submitLabel,
  pending,
  onSubmit,
  onCancel,
  size = "default",
  className,
}: WornDateFormProps) {
  const t = useTranslations("common");
  const inputId = useId();
  const errorId = useId();
  const [date, setDate] = useState(today);
  const inFuture = date > today;
  const canSubmit = date !== "" && !inFuture && !pending;
  const compact = size === "sm";

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (canSubmit) onSubmit(date);
  };

  return (
    <form onSubmit={handleSubmit} className={cn("space-y-1.5", className)}>
      <Label htmlFor={inputId} className={compact ? "text-xs" : undefined}>
        {t("wornDate.label")}
      </Label>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          id={inputId}
          type="date"
          value={date}
          max={today}
          required
          autoFocus
          aria-invalid={inFuture}
          aria-describedby={inFuture ? errorId : undefined}
          onChange={(event) => setDate(event.target.value)}
          className={cn("w-auto", compact && "h-7 text-xs")}
        />
        <Button
          type="submit"
          size="sm"
          className={compact ? "h-7 text-xs" : undefined}
          disabled={!canSubmit}
        >
          {pending && (
            <Loader2
              className={cn(
                "animate-spin mr-1",
                compact ? "h-3 w-3" : "h-4 w-4",
              )}
            />
          )}
          {submitLabel}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className={compact ? "h-7 text-xs" : undefined}
          onClick={onCancel}
        >
          {t("cancel")}
        </Button>
      </div>
      {inFuture && (
        <p id={errorId} role="alert" className="text-xs text-destructive">
          {t("wornDate.future")}
        </p>
      )}
    </form>
  );
}
