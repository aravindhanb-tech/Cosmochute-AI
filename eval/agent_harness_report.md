# Agent harness: tools and documents per turn

| scope | question | tools called | document | decided by |
|---|---|---|---|---|
| all | could you please explain the nasa system engineering? | index.answer, sharepoint.ask | NASA Systems Engineering Handbook.pdf | semantic router |
| all | what are the phases? | sharepoint.ask | NASA Systems Engineering Handbook.pdf | deterministic |
| all | just i want to know about simulator system on MMX rover find it | index.answer, sharepoint.ask | MMX Rover Simulator System Description.pdf | semantic router |
| all | what does it say about thermal? | sharepoint.ask | MMX Rover Simulator System Description.pdf | deterministic |
| all | compare active and passive suspension | index.answer, sharepoint.ask | Suspension System Trade-Off.pdf | trained router |
| all | who messaged me on teams? | teams.messages, teams.messages | - | deterministic |
| all | what meetings do I have tomorrow? | calendar.meetings | - | deterministic |
| all | what does the working on the boundaries document say about design philosophy? | sharepoint.ask | WorkingOnTheBoundaries Design Process.pdf | deterministic |
| all | explain the simulator system again | index.answer, sharepoint.ask | MMX Rover Simulator System Description.pdf | semantic router |
| all | could you please explain the nasa system engineering? | index.answer, sharepoint.ask | NASA Systems Engineering Handbook.pdf | semantic router |
| all | who messaged me on teams? | teams.messages, teams.messages | - | deterministic |
| all | what he asked me about can u confirm this ? | teams.messages, teams.messages | - | session context |
| all | could u take screenshot of that message | teams.messages, teams.messages | - | session context |
| all | show my messages from Sam | teams.messages, teams.messages | - | deterministic |
| all | could u take screenshot of that message with the table | teams.messages, teams.messages | - | session context |
| all | what does the suspension trade-off recommend? | index.answer, sharepoint.ask | Suspension System Trade-Off.pdf | semantic router |
| all | what meetings do I have tomorrow? | calendar.meetings | - | deterministic |
| all | who is organising it? | calendar.get_meeting_details | - | session context |
| all | thanks | (none) | - | conversation |
| all | Prepare me for the meeting "Simulator thermal review" on today | calendar.meeting_detail, teams.messages, teams.messages, sharepoint.ask | - | deterministic |
| all | what meetings do I have tomorrow? | calendar.meetings | - | deterministic |
| m365 | could you please explain the nasa system engineering? | sharepoint.ask | NASA Systems Engineering Handbook.pdf | deterministic |
| m365 | just i want to know about simulator system on MMX rover find it | sharepoint.ask | MMX Rover Simulator System Description.pdf | deterministic |
