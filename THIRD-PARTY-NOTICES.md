# Third-party notices

The project itself is licensed under the MIT licence in [LICENSE](LICENSE). That licence covers the original code, scripts and text of this repository only. The items below carry their own terms and are not relicensed by it.

## Bundled files

| Component | Location | Terms | Status |
|-----------|----------|-------|--------|
| DejaVu fonts | `Demo/data/generator/fonts/` | See [LICENSE-DejaVu.txt](Demo/data/generator/fonts/LICENSE-DejaVu.txt) | Included with its licence text |
| Fluent UI System Icons | `Demo/src/workbench/web/src/` and the inline icon sprite in `KnowBeforeYouGo/know-before-you-go.html` | MIT, see [LICENSE-fluentui-system-icons.txt](Demo/src/workbench/web/src/LICENSE-fluentui-system-icons.txt) | Included with its licence text |
| Azure architecture icons | `Demo/docs/schematics/icons/` and the draw.io, SVG and PNG diagram files that embed them (listed below) | Microsoft icon terms, **not** the MIT licence | Microsoft material, not covered by this repository's MIT licence. See the section below |

## Microsoft Azure architecture icons

The Azure architecture icons are Microsoft material. **They are not covered by the MIT licence of this repository** and the repository owner does not claim any right in them. They are included under Microsoft's published icon terms, which the authors have not verified for this use; read them before you reuse the diagrams or the icons. The terms are on the Microsoft page "Azure icons" (Azure Architecture Center): <https://learn.microsoft.com/azure/architecture/icons/>. That page is the authority; this notice is only a pointer to it and is not legal advice or a statement that any use is cleared.

Where they are:

* `Demo/docs/schematics/icons/` (the icon folder).
* The draw.io sources that embed icon images (83 embedded images in all): `Demo/docs/schematics/01-context-components.drawio`, `Demo/docs/schematics/04-deployment-resources.drawio` and `Demo/docs/schematics/05-identity-roles-trust.drawio`.
* The SVG diagrams that embed icons as images: `Demo/docs/schematics/01-context-components.svg`, `Demo/docs/schematics/03-presentation-state-machine.svg`, `Demo/docs/schematics/04-deployment-resources.svg` and `Demo/docs/schematics/05-identity-roles-trust.svg`.
* Any PNG export of those diagrams in `Demo/docs/schematics/` (for example `01-context-components.png`).

If you reuse the diagrams or the icons outside architecture diagrams and documentation, or you are unsure the terms allow your use, check Microsoft's terms first, or remove the icon folder and the files above and re-render the diagrams without the icons.

## Container images and registries

* ClamAV runs as a container image that the deployment imports into the estate's own registry by pinned digest. It is not redistributed here and keeps its own licence (GPL-2.0).
* Python and npm dependencies are installed from the public registries when you build or test. They are pinned in the lock files (for example `Demo/src/workbench/web/package-lock.json` and the `requirements*.lock` files next to each service) and are not redistributed in this repository. Each package keeps its own licence.
