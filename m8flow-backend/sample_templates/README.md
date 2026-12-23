# Sample Templates

Pre-built workflow templates that can be loaded into the database on startup.

## Templates included

| ZIP file | Description |
|----------|-------------|
| [`Single Approval - ( WFH Approval Process with Timeout ).zip`](#template-1) | WFH Approval Process with Timeout |
| [`Two-Step Leave Approval with Email Notifications.zip`](#template-2) | Two-Step Leave Approval with Email Notifications |
| [`Approval with Conditional Escalation - ( Expense Claim Process with DMN ).zip`](#template-3) | Expense Claim Process with DMN-based conditional escalation |
| [`Form-Driven Approval with Dynamic Assignee - ( IT Support Complaint Handling ).zip`](#template-4) | IT Support Complaint Handling with dynamic assignee |
| [`Salesforce Lead Creation with Slack Notification.zip`](#template-5) | Salesforce Lead Creation with Slack Notification |
| [`PostgreSQL Table Lifecycle Management.zip`](#template-6) | PostgreSQL Table Lifecycle Management |
| [`Expense Claim with DMN and SMTP Connector.zip`](#template-7) | Expense claim approval combining a form, DMN auto-approval routing, and SMTP email notifications |
| [`Recurring Timer Start Verification.zip`](#template-8) | Verifies that a published recurring timer start creates independent process instances automatically |
| [`Eligibility Check Child.zip`](#template-9) | Reusable child process for the call-activity mapping example |
| [`Call Activity Data Mapping.zip`](#template-10) | Shows renamed child-process input/output mappings and keeps unmapped data private |
| [`Cron Timer Start.zip`](#template-11) | Demonstrates a recurring Camunda-style cron timer start |



## Automatic loading via environment variable

Set `M8FLOW_LOAD_SAMPLE_TEMPLATES=true` in your `.env` file (or export it) before starting the backend:

```env
M8FLOW_LOAD_SAMPLE_TEMPLATES=true
```

On startup the backend will:

1. Scan this directory for `.zip` files.
2. Skip any template whose key already exists in the database (no duplicates).
3. Extract each ZIP file, store the contained files on the filesystem, and insert a row into the `m8flow_templates` table.
4. Templates are created as **PUBLIC** and **published**, so every user can see and use them immediately.
5. The canonical shared-realm tenant owns the templates.

Accepted truthy values: `true`, `1`, `yes`, `on` (case-insensitive).

The variable defaults to `false` so templates are never loaded unless you opt in.

## Manual import via the UI

If you prefer not to enable automatic loading, you can import templates one-by-one through the Templates UI:

1. Download the desired `.zip` file from this directory.
2. Open the M8Flow frontend and navigate to **Templates**.
3. Use the **Import** button and upload the ZIP.

---

# User Assignment Using Keycloak Groups

Each user/manual task is placed in a **BPMN lane named after a Keycloak group**. At runtime the task is offered to every member of that group in the active tenant — no per-user configuration is required.

### Default Groups

| Group           | Purpose                                |
| --------------- | -------------------------------------- |
| Submitters     | Users initiating requests              |
| Approvers      | Approval and review activities         |
| Designers      | Content creation and design activities |
| Support        | Support and complaint handling         |
| Administrators | Administrative and operational tasks   |
| Viewers        | Read-only access                       |

These groups are provisioned by default in every tenant (see `src/m8flow_backend/config/keycloak/default_groups.json`). Add users to the relevant group under **Administration → Groups** (or in Keycloak) and they will immediately be able to claim and complete tasks in the matching lane.

### Benefits

- No hardcoded users
- Easier environment setup
- Better RBAC alignment
- Consistent template behavior across deployments
- Simplified onboarding

## Using Sample Templates

### General Prerequisites

> **Complete all steps below before starting any sample template process. Skipping any step will cause the workflow to fail or stall.**

**1. Ensure the default groups have members**

Each template assigns tasks to the default Keycloak groups above. Make sure the groups used by the template you are running (for example `Submitters` and `Approvers`) have at least one member in your tenant.

- Go to **Administration → Groups** and add users to the relevant groups.
- Any member of a lane's group can claim and complete that lane's tasks — no individual user assignment is needed.

**2. Configure a connector profile before starting the process**

Templates that integrate with external services (SMTP email, Salesforce, Slack, PostgreSQL) get their credentials from a **connector profile** named `default`. Each service task carries a `m8flow_profile` parameter instead of embedded credentials, so nothing sensitive lives in the BPMN. If the profile is missing, the service task fails at runtime with a message naming it.

- Go to **Connectors** in the M8Flow UI, find the connector, and click **Configure**.
- Create a profile named `default` and fill in the fields listed in the template's guide below.
- One profile serves every template using that connector; you only create it once.

If you already configured these connectors the older way (individual secrets under **Configuration → Secrets**), a `default` profile is created from those values automatically the first time you open Connectors — no re-entry needed.

> Templates imported before this change (version `V1`) still reference `M8FLOW_SECRET` secrets directly and keep working. The `V2` copies listed below use profiles.

**3. (Optional) Map lanes to different groups**

The lane names in each template (e.g. `Approvers`, `Support`) correspond directly to Keycloak group identifiers. If your tenant organises work under different groups, open the template in the **Process Editor**, select the lane, and rename it to the target group identifier (for example `Reviewers`). Everyone in that group will then be able to claim and complete the lane's tasks.

---

### Template-by-Template Guide

---

<a id="template-1"></a>

#### 1. `Single Approval - ( WFH Approval Process with Timeout ).zip`

This is a single approval workflow for Work From Home requests. It uses a timer so that if the manager does not respond to the request, it will automatically time out after **1 day**.

**Task assignment (Keycloak groups):**
- **Submit WFH Request** → `Submitters`
- **Review WFH Request** → `Approvers`

**Prerequisites:**
- Make sure the `Submitters` and `Approvers` groups have members in your tenant (**Administration → Groups**).
- No secrets required for this template.

---

<a id="template-2"></a>

#### 2. `Two-Step Leave Approval with Email Notifications.zip`

This is a two-step leave approval workflow. The employee submits a leave request, the Manager reviews it first, and then HR makes the final decision. Email notifications (approved / rejected) are sent to the employee automatically at each step via SMTP.

**Task assignment (Keycloak groups):**
- **Submit Leave Request** → `Submitters`
- **Manager Review Leave Request** → `Approvers`
- **HR Review Leave Request** → `Approvers`

**Prerequisites:**
- Make sure the `Submitters` and `Approvers` groups have members in your tenant (**Administration → Groups**).
- Create a `default` **SMTP** profile under **Connectors → SMTP → Configure** before starting the process:
  - **Username** — your SMTP username / sender email
  - **Password** — your SMTP password or app-specific password
  - **SMTP Host** — your SMTP host
  - **SMTP Port** — 25, 587 (STARTTLS) or 465 (SSL/TLS)

---

<a id="template-3"></a>

#### 3. `Approval with Conditional Escalation - ( Expense Claim Process with DMN ).zip`

This is an expense claim workflow with DMN-based automatic eligibility checking. The employee submits an expense claim, the Manager reviews it, and if approved, a DMN rule (`check_eligibility`) evaluates whether the claim can be auto-approved or if it needs Finance team review.

**Task assignment (Keycloak groups):**
- **Submit Expense Claim** → `Submitters`
- **Review Expense Claim** (Manager) → `Approvers`
- **Review Expense Claim (Finance)** → `Approvers`

The DMN auto-approval logic (`check_eligibility`) is unchanged.

**Prerequisites:**
- Make sure the `Submitters` and `Approvers` groups have members in your tenant (**Administration → Groups**).
- No secrets required for this template.

---

<a id="template-4"></a>

#### 4. `Form-Driven Approval with Dynamic Assignee - ( IT Support Complaint Handling ).zip`

This workflow handles IT support complaints. The submitter registers a complaint and selects a complaint type (Hardware or Software). The workflow then dynamically routes the complaint to the correct support team member based on the type selected.

**Task assignment (Keycloak groups):**
- **Submit Customer Complaint** → `Submitters`
- **Review Software Complaint** → `Approvers`
- **Review Hardware Complaint** → `Approvers`

Gateway routing based on `complaint_type` is unchanged.

**Prerequisites:**
- Make sure the `Submitters` and `Approvers` groups have members in your tenant (**Administration → Groups**).
- No secrets required for this template.

---

<a id="template-5"></a>

#### 5. `Salesforce Lead Creation with Slack Notification.zip`

This workflow allows any user to enter lead details via a form, creates the lead in Salesforce using the API, and then sends a notification to a Slack channel confirming the lead was created.

**Task assignment (Keycloak groups):**
- **Enter Lead Details** (data entry) → `Submitters`
- **Process Completed** (manual confirmation) → `Administrators`

The data-preparation script tasks (Initialize Lead Data, Prepare Salesforce Payload, Prepare Slack Notification) are not user-assignment scripts and are unchanged.

**Prerequisites:**
- Make sure the `Submitters` and `Administrators` groups have members in your tenant (**Administration → Groups**).
- This template uses two connectors, so create a `default` profile for each under **Connectors → … → Configure** before starting the process.
- `default` **Salesforce** profile:
  - **Access Token** — Salesforce OAuth access token
  - **Instance URL** — your Salesforce instance URL (e.g. `https://yourorg.salesforce.com`)
  - **Refresh Token** — Salesforce OAuth refresh token
  - **Client ID** — Salesforce Connected App client ID
  - **Client Secret** — Salesforce Connected App client secret
- `default` **Slack** profile:
  - **Bot Token** — Slack Bot token (starts with `xoxb-`)
  - **Default Channel** — the ID of the Slack channel to post the notification to

---

<a id="template-6"></a>

#### 6. `PostgreSQL Table Lifecycle Management.zip`

This workflow demonstrates reading from and writing to a PostgreSQL database directly through the workflow engine. It walks through a user registration scenario where data is inserted into and retrieved from a Postgres table.

**Task assignment (Keycloak groups):**
- All manual tasks — **Confirm Table Creation**, **Confirm Data Insertion**, **Display Records**, **Deletion Completed** → `Administrators`

The PostgreSQL database service tasks are unchanged.

**Prerequisites:**
- Make sure the `Administrators` group has members in your tenant (**Administration → Groups**).
- Create a `default` **PostgreSQL** profile under **Connectors → PostgreSQL → Configure** before starting the process:
  - **Connection String** — full PostgreSQL connection string, e.g. `dbname=databasename user=username password=password host=hostname port=portnumber`

---

<a id="template-7"></a>

#### 7. `Expense Claim with DMN and SMTP Connector.zip`

This is a complete expense claim approval workflow that combines a user form, a DMN decision table, and the SMTP email connector in a single process. The employee submits an expense claim; a DMN rule (`Check Approval Route`) evaluates the amount and **auto-approves claims of $1000 or less**, while larger claims are routed to a manager for review. In every case an email notification (approved / rejected) is sent to the requester via SMTP.

**Task assignment (Keycloak groups):**
- **Submit Expense Claim** → `Submitters`
- **Review Expense Claim** (Manager — only for amounts over $1000) → `Approvers`

DMN routing (`amount <= 1000` → auto-approve) and the approval / rejection email logic are unchanged.

**Prerequisites:**
- Make sure the `Submitters` and `Approvers` groups have members in your tenant (**Administration → Groups**).
- Create a `default` **SMTP** profile under **Connectors → SMTP → Configure** before starting the process:
  - **Username** — your SMTP username / sender email
  - **Password** — your SMTP password or app-specific password
  - **SMTP Host** — your SMTP host
  - **SMTP Port** — 25, 587 (STARTTLS) or 465 (SSL/TLS)

---

<a id="template-8"></a>

#### 8. `Recurring Timer Start Verification.zip`

This minimal process is for checking automatic recurring timer starts in a running M8Flow deployment. It has a timer start event configured with `R/PT1M` (once per minute), followed by a user task. The user task intentionally remains open so each automatically created process instance stays visible while you inspect the results.

**How to verify it:**

1. Import the ZIP from **Templates**, create a process model from it, then publish the model. Do not use **Start process**; timer-start models should create instances without a manual start.
2. Wait up to about 70 seconds for the first instance. The Compose Beat poll interval is 10 seconds by default, so an occurrence may appear shortly after its one-minute due time.
3. Open **Process Instances**, filter to this model, and confirm a new instance appears about once per minute with the **User Input Required** status.
4. Leave the first instance open while waiting for the next occurrence. A second independent instance should appear even though the first has not completed.
5. Complete the user tasks if desired. Pause or unpublish the model to stop future timer occurrences.

The inspection task is assigned to the `reviewer` lane. The default `reviewer` account in the tenant realm template belongs to the matching Keycloak group. For an existing tenant, add the reviewer account to the tenant's `reviewer` group if it is not already a member.

If no instance appears after two minutes, check that the model is published, the Celery Beat and worker services are healthy, and exactly one Celery Beat instance is running.

The editable BPMN source is [`Recurring Timer Start Verification.bpmn`](Recurring%20Timer%20Start%20Verification.bpmn).

---

<a id="template-9"></a>

#### 9. `Eligibility Check Child.zip`

This reusable child process declares an `applicantName` input and a `decision` output in the process-level `ioSpecification`. The **Evaluate applicant** script task also displays task-level I/O declarations with those names. The process-level declarations are the values used by the Call Activity mapping and the child script. Import and publish this child before configuring the **Call Activity Data Mapping** parent template. If you edit the process-level declarations, keep their IDs and names aligned with `applicantName` and `decision`, then republish the child and reselect it in the parent.

The editable BPMN source is [`Eligibility Check Child.bpmn`](Eligibility%20Check%20Child.bpmn), and the in-template guide is [`Eligibility Check Child.md`](Eligibility%20Check%20Child.md).

---

<a id="template-10"></a>

#### 10. `Call Activity Data Mapping.zip`

This customer-intake example contains one executable parent process. The separately published **Eligibility Check Child** is invoked by the Call Activity. The parent maps `customerName` to the child's `applicantName` input, then maps the child's `decision` output to the parent's `eligibilityResult`. It checks that the parent's `privateMemo` remains unchanged and the child's unmapped `childAuditCode` does not leak back.

Import **Eligibility Check Child.zip** first, create a process model from it, and publish it. Then import this template and create the parent model. Select **Check customer eligibility**, use **Search** in Called Element to choose the published child model, and create the input/output mappings.

Publish and start the parent process directly. Since it has one executable process and no collaboration, starting it does not ask for an executable pool or correlation key. The example completes automatically when the associations work; script tasks fail the process if a mapping or data-isolation assertion fails. See [BPMN support](../../docs/reference/bpmn-support.md#call-activities) for the supported mapping subset and compatibility behavior.

The editable BPMN source is [`Call Activity Data Mapping.bpmn`](Call%20Activity%20Data%20Mapping.bpmn), and the in-template guide is [`Call Activity Data Mapping.md`](Call%20Activity%20Data%20Mapping.md).

---

<a id="template-11"></a>

#### 11. `Cron Timer Start.zip`

This minimal process uses a Camunda-style cron timer start with the expression
`0 0/1 * * * ?`, which starts a new process instance at the beginning of every
minute. The instance reaches **Inspect cron occurrence**, a user task assigned
to the `reviewer` lane, so each timer occurrence remains visible while you test.

**How to verify it:**

1. Import the ZIP from **Templates**, create a process model, and publish it. Do
   not click **Start process**; this process starts from its timer.
2. Confirm the modeler shows one active timer start and wait up to about 70
   seconds for the first instance. The default scheduler poll interval is 10
   seconds.
3. In **Process Instances**, confirm the new instance reaches **User Input
   Required**. Leave it open and wait for another minute to verify a second
   independent instance is created.
4. Pause or unpublish the model to stop future timer occurrences.

The task uses the `reviewer` lane. Ensure a reviewer user belongs to that group
in the active tenant to see and complete the tasks. This model contains one
executable process and no collaboration, so it starts without a pool or
correlation-key prompt.

The editable BPMN source is [`Cron Timer Start.bpmn`](Cron%20Timer%20Start.bpmn).
