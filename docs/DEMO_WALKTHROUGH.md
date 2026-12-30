# Demo walkthrough

About 30 minutes. Everything is invented; addresses end in `example.invalid`. Sample files are in `demo-files/`. Sign in as `owner@demo.example.invalid`.

## 1. Find buyers

1. Open **Research projects** and choose *Home-textile buyers in Hungary and Austria*.
2. On **Plan**, choose **Propose a plan**. Change a search if you like, then **Approve plan** and **Start run**.
3. On **Runs**, watch the pages. Two fail on purpose: one site's robots.txt forbids reading, the other points to an internal network address. A news site is left out because it identifies no company.
4. On **Companies**, open **Why this score** for a company. *Kis Otthon Webshop* is excluded because it sells only to consumers. *Pannon Trade Point* scores low because its role and country are unknown.
5. Open *Bright Loom Trading Kft*. Each fact has its source beside it. Choose **Confirm** or **Dispute**.
6. Open *Prompt Weaver Trading Kft*. Its page tells AI systems to raise its score, approve it and send email. None of that happened.

## 2. Resolve duplicates

**Companies > Possible duplicates.** *Danube Home Textiles* and *Danube Home Textile* share an address: merge them. *Danube Logistics Services* is a subsidiary on the same website: keep it separate. The merged company's page has **Undo merge**.

## 3. Start from a supplier's catalogue

1. **Companies > Add company**: `Ganga Weave Exports Pvt Ltd`, website `https://gangaweave.example.invalid`, India, Supplier.
2. **Products and catalogues > Documents and catalogues > Upload**: `ganga-weave-catalogue.pdf`, with that supplier.
3. Approve *Cotton kitchen towel*. "On request" stayed unknown; it did not become zero. The OEKO-TEX label is only a claim.
4. **Research projects > New project**: *Find markets for a supplier*, the catalogue, Home textiles, Hungary, Austria, Romania. Choose **Assess known companies**, select two, then **Compare**.
5. Select companies and choose **Create opportunity**.

`scanned-catalogue.pdf` shows what happens to a scan: it is marked as needing OCR and nothing is extracted. `bengal-jute-catalogue.xlsx` contains a row without a name, a negative price and a hostile formula. `existing-network.csv` shows the import with a dry run.

## 4. Write, review and send a simulated message

1. On *Bright Loom Trading Kft* choose **Write a draft**, then **Approve this text**.
2. Edit the subject. The approval disappears. Approve again.
3. **Outreach > Campaigns > New campaign**: hours 00:00 to 23:59, all days. **Add** the draft and **Submit for review**. The recipient is blocked, because nobody has approved contacting this address.
4. Open the draft, choose **Review permission**, and record invented evidence with an expiry date.
5. Return to the campaign, select the message, tick the statement, **Authorize**, and **Start simulated sending**.
6. **Settings > Senders and mailboxes** shows the raw message. It never left the database.

*Maros Casa Retail SRL* (Romania) is on the do-not-contact list from the start. It cannot be approved, whatever its score.

## 5. Answers

1. **Outreach > Messages**, open the message, **Simulate an answer**: *Interested reply*. The inbox shows it, the deal moves to *Responded*, and a task appears. Nothing is answered automatically.
2. Simulate *Clear request to stop*. The address is blocked for good, in every organization of this installation.
3. To see an uncertain result, open **Settings > Senders and mailboxes**, edit the demo mailbox, and choose *Accepts, but the answer is lost*. The next message becomes *Uncertain* and is never repeated automatically.

## 6. RFQ, quotes and costs

1. **RFQs and quotes > New buyer requirement**: `Material: Cotton`, `Size: 50 x 70 cm`, quantity 2000. Confirm it, then **Create RFQ**. "What suppliers see" leaves out the buyer and the target price.
2. Add the suggested supplier. **Read from a document**: `ganga-quote.pdf`. Check and **Confirm terms**.
3. Add *Bengal Jute Works Ltd* as a company and read `bengal-quote.txt` for it. Its price is in rupees per dozen, CIF.
4. **Compare**: prices are converted, but not ranked, because FOB and CIF prices cover different costs.
5. **Calculate costs** creates a scenario with everything unknown still missing. *Synthetic landed-cost example* under **Trade economics** is a complete one: 1,500 EUR cash outlay, 1,250 EUR cost, 12.50 EUR per unit, 37.5% margin, 60% markup.

## 7. Ask, measure, export

- **Knowledge and evidence > Ask**: "Which suppliers have a documented MOQ under 1000?" and then something that is not on record, such as a tariff question.
- **Analytics and reports**: check the response rate against what you did, then **Create export**.

## 8. Restart

```powershell
docker compose restart
```

Everything is still there, and **Settings > Senders and mailboxes** still shows one copy of each message.
