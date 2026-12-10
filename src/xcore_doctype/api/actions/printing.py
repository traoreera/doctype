"""Actions `@action` du plugin — domaine `printing` (extraites de `plugin.py`,
mêmes méthodes, dispatch inchangé via `AutoDispatchMixin.handle`)."""

from ._base import _need
import base64
from xcore.sdk import action
from xcore_doctype.security.context import RequestContext



class _PrintActions:

    @action("doc.print.templates")
    async def doc_print_templates(self, payload: dict) -> dict:
        """Les gabarits d'impression d'un type, et si le moteur PDF est installé (voir `print_service.py`)."""

        async def op(ctx: RequestContext) -> dict:
            return await self.printer.templates(ctx, _need(payload, "doctype"))

        return await self._run("doc.print.templates", op)


    @action("doc.print")
    async def doc_print(self, payload: dict) -> dict:
        """L'aperçu HTML d'un document. Imprimer, c'est LIRE : aucun grant d'impression, le périmètre de lecture suffit."""

        async def op(ctx: RequestContext) -> dict:
            return await self.printer.render(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                template=payload.get("template"), letterhead=payload.get("letterhead"),
            )

        return await self._run("doc.print", op)


    @action("doc.print.pdf")
    async def doc_print_pdf(self, payload: dict) -> dict:
        """Le PDF, en base64 — un canal IPC transporte du JSON, pas des octets. `503 pdf_engine_missing` sans le paquet."""

        async def op(ctx: RequestContext) -> dict:
            content, filename = await self.printer.pdf(
                ctx, _need(payload, "doctype"), _need(payload, "name"),
                template=payload.get("template"), letterhead=payload.get("letterhead"),
            )
            return {"filename": filename, "content_type": "application/pdf", "size": len(content),
                    "pdf_base64": base64.b64encode(content).decode("ascii")}

        return await self._run("doc.print.pdf", op)


    @action("doc.print.override.get")
    async def doc_print_override_get(self, payload: dict) -> dict:
        """Ce que l'éditeur de gabarits ouvre (§10) : le gabarit, d'où il vient, et s'il est modifiable ici."""

        async def op(ctx: RequestContext) -> dict:
            return await self.printer.override(ctx, _need(payload, "doctype"), payload.get("template"))

        return await self._run("doc.print.override.get", op)


    @action("doc.print.override.save")
    async def doc_print_override_save(self, payload: dict) -> dict:
        """Enregistre le gabarit de l'organisation. Périmètre d'écriture TOTAL exigé sur le type."""

        async def op(ctx: RequestContext) -> dict:
            return await self.printer.save_override(ctx, _need(payload, "doctype"), _need(payload, "template"))

        return await self._run("doc.print.override.save", op)


    @action("doc.print.override.delete")
    async def doc_print_override_delete(self, payload: dict) -> dict:
        async def op(ctx: RequestContext) -> dict:
            return await self.printer.delete_override(ctx, _need(payload, "doctype"), payload.get("template"))

        return await self._run("doc.print.override.delete", op)


    @action("doc.print.preview")
    async def doc_print_preview(self, payload: dict) -> dict:
        """L'aperçu d'un gabarit NON enregistré : les mêmes contrôles qu'un enregistrement, et aucune écriture."""

        async def op(ctx: RequestContext) -> dict:
            return await self.printer.preview(
                ctx, _need(payload, "doctype"), _need(payload, "name"), _need(payload, "template"), payload.get("letterhead")
            )

        return await self._run("doc.print.preview", op)


    @action("doc.print.preview.pdf")
    async def doc_print_preview_pdf(self, payload: dict) -> dict:
        """Le PDF d'un gabarit NON enregistré (le seul aperçu qui montre le fond PDF), en base64 comme `doc.print.pdf`."""

        async def op(ctx: RequestContext) -> dict:
            content, filename = await self.printer.preview_pdf(
                ctx, _need(payload, "doctype"), _need(payload, "name"), _need(payload, "template"), payload.get("letterhead")
            )
            return {"filename": filename, "content_type": "application/pdf", "size": len(content),
                    "pdf_base64": base64.b64encode(content).decode("ascii")}

        return await self._run("doc.print.preview.pdf", op)

