# Project thread participants

PDO adapts the whole-token agent mention matching from OpenAgents, workspace/frontend/lib/people-mentions.ts, revision 4d8890c382ae0951ee29090ace8d292232099a3c, under the [Apache 2.0 license](LICENSE.Apache-2.0). The Python implementation in services/api/app/runtime/routing.py adds case folding, reserved group aliases and matching against the current room. The web client mirrors token boundaries when inserting mentions into an existing draft.

The project roster uses PDO project memberships and agent definitions. Access remains with the project. No OpenAgents service, external workspace, email invitation or device registration is involved.
