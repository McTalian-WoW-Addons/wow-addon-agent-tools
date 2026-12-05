await agent('a', { agentType: `wow-dev:backtick-reviewer`, model: `backtick-model` })
await agent('b', { 'agentType': 'wow-dev:quoted-key-reviewer', "model": "quoted-key-model" })
await agent('c', { agentType: `wow-dev:${kind}-reviewer` })
