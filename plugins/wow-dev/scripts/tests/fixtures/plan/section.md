### In-game verification — plan for 0123456

Run `/wow-dev:flavor-verify --pr 123`: builds 0123456 (alpha), deploys, then per flavor:

| Flavor | Required | Why | Type in chat (own line) | Then | Agent reads |
| --- | --- | --- | --- | --- | --- |
| classic_era | yes | no C_Texture.GetAtlasInfo \| atlas fallback changed | `/addon verify items icons` | click **Reload** | Verify, Smoke Test, Integration Test |
| retail | no | same path as before | — | — | — |

| ID | Scenario | Kind | Flavors | Evidence the agent checks |
| --- | --- | --- | --- | --- |
| S1 | Upgrade arrow on item rows | scripted | classic_era, retail | Verify: `Items: upgrade arrow shown`; `Items: no arrow on <gray> \| junk` |
| S2 | Quest item border | proposed | classic_era | not graded: proposed step `quest border` (`Quest: border shown`) |
| S3 | Arrow looks aligned | eyeball | classic_era, retail | your answer<br>1. Loot an upgrade<br>2. Look at the arrow<br>Why: appearance |

<!-- wow-dev:verify-plan
{
  "schema": 1,
  "repo": "McTalian-WoW-Addons/Addon",
  "pr": 123,
  "sha": "0123456789abcdef0123456789abcdef01234567",
  "command": {
    "base": "/addon verify",
    "full": "all",
    "list": "list",
    "noReload": "noreload",
    "endsWith": "reload-click"
  },
  "suite": "Verify",
  "alsoRead": [
    "Smoke Test",
    "Integration Test"
  ],
  "flavors": [
    {
      "name": "classic_era",
      "required": true,
      "why": "no C_Texture.GetAtlasInfo | atlas fallback changed",
      "words": "items icons"
    },
    {
      "name": "retail",
      "required": false,
      "why": "same path as before",
      "words": "items icons"
    }
  ],
  "scenarios": [
    {
      "id": "S1",
      "title": "Upgrade arrow on item rows",
      "kind": "scripted",
      "flavors": [
        "classic_era",
        "retail"
      ],
      "tags": [
        "items"
      ],
      "suite": "Verify",
      "cases": [
        "Items: upgrade arrow shown",
        "Items: no arrow on <gray> | junk"
      ],
      "suggestedStep": null,
      "steps": null,
      "reason": null,
      "source": "diff"
    },
    {
      "id": "S2",
      "title": "Quest item border",
      "kind": "proposed",
      "flavors": [
        "classic_era"
      ],
      "tags": [],
      "suite": null,
      "cases": null,
      "suggestedStep": {
        "name": "quest border",
        "tags": [
          "highlights"
        ],
        "assertions": [
          "Quest: border shown"
        ],
        "flavors": [
          "classic_era"
        ]
      },
      "steps": null,
      "reason": null,
      "source": "flavor-compat:F2"
    },
    {
      "id": "S3",
      "title": "Arrow looks aligned",
      "kind": "eyeball",
      "flavors": [
        "classic_era",
        "retail"
      ],
      "tags": [
        "icons",
        "items"
      ],
      "suite": null,
      "cases": null,
      "suggestedStep": null,
      "steps": [
        "Loot an upgrade",
        "Look at the arrow"
      ],
      "reason": "appearance",
      "source": "diff"
    }
  ]
}
-->
