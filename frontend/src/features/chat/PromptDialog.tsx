import { useEffect, useState } from "react";

import { Button } from "@/components/ui/Button";
import { Modal } from "@/components/ui/Modal";
import { Input } from "@/components/ui/Field";
import { useI18n } from "@/i18n";

/** 目标 / 反馈这类"输入一句话"的单行弹窗。 */
export function PromptDialog({
  open,
  title,
  placeholder,
  hint,
  onClose,
  onSubmit,
}: {
  open: boolean;
  title: string;
  placeholder: string;
  hint?: string;
  onClose: () => void;
  onSubmit: (value: string) => void;
}) {
  const { t } = useI18n();
  const [value, setValue] = useState("");

  useEffect(() => {
    if (open) setValue("");
  }, [open]);

  return (
    <Modal
      open={open}
      onOpenChange={(next) => !next && onClose()}
      title={title}
      description={hint}
      footer={
        <>
          <Button variant="secondary" size="sm" onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!value.trim()}
            onClick={() => onSubmit(value)}
          >
            {t("common.save")}
          </Button>
        </>
      }
    >
      <Input
        value={value}
        onChange={(event) => setValue(event.target.value)}
        placeholder={placeholder}
        autoFocus
        onKeyDown={(event) => {
          if (event.key === "Enter" && value.trim()) onSubmit(value);
        }}
      />
    </Modal>
  );
}
