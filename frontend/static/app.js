
const API_BASE = "";

async function fetchStats() {
    const response = await fetch(`${API_BASE}/api/stats`);

    if (!response.ok) {
        throw new Error("Unable to load dashboard statistics.");
    }

    const stats = await response.json();

    document.getElementById("total-transactions").textContent =
        Number(stats.total_transactions || 0).toLocaleString("en-IN");

    document.getElementById("total-amount").textContent =
        new Intl.NumberFormat("en-IN", {
            style: "currency",
            currency: "INR",
            maximumFractionDigits: 2
        }).format(stats.total_amount || 0);

    document.getElementById("successful-transactions").textContent =
        Number(stats.successful_transactions || 0).toLocaleString("en-IN");

    document.getElementById("failed-transactions").textContent =
        Number(stats.failed_transactions || 0).toLocaleString("en-IN");

	document.getElementById("average-amount").textContent =
    new Intl.NumberFormat("en-IN", {
        style: "currency",
        currency: "INR",
        maximumFractionDigits: 2
    }).format(stats.average_amount || 0);

document.getElementById("success-rate").textContent =
    `${stats.success_rate || 0}%`;

document.getElementById("failure-rate").textContent =
    `${stats.failure_rate || 0}%`;

document.getElementById("success-progress").style.width =
    `${stats.success_rate || 0}%`;

document.getElementById("failure-progress").style.width =
    `${stats.failure_rate || 0}%`;

const paymentMethods = document.getElementById("payment-methods");

paymentMethods.innerHTML = stats.payment_methods.map(method => `
    <div class="analytics-row">
        <div>
            <strong>${escapeHTML(method.payment_method)}</strong>
            <span>${method.transaction_count} transaction(s)</span>
        </div>

        <strong>
            ${new Intl.NumberFormat("en-IN", {
                style: "currency",
                currency: "INR",
                maximumFractionDigits: 2
            }).format(method.total_amount)}
        </strong>
    </div>
`).join("");

    populatePaymentMethodFilter(stats.payment_methods);
}


// Payment method options come from the methods actually present in the
// database, so new methods appear without a frontend change.
function populatePaymentMethodFilter(paymentMethods) {
    const select = document.getElementById("method-filter");
    const selected = select.value;

    const methods = [...new Set(
        paymentMethods.map(method => String(method.payment_method ?? ""))
    )].filter(Boolean).sort();

    select.innerHTML = `<option value="">All payment methods</option>` +
        methods.map(method => `
            <option value="${escapeHTML(method)}">${escapeHTML(method)}</option>
        `).join("");

    if (methods.includes(selected)) {
        select.value = selected;
    }
}


const FILTER_IDS = [
    "search-filter",
    "method-filter",
    "status-filter",
    "risk-filter"
];

function buildTransactionQuery() {
    const params = new URLSearchParams();

    const search = document.getElementById("search-filter").value.trim();
    const method = document.getElementById("method-filter").value;
    const status = document.getElementById("status-filter").value;
    const risk = document.getElementById("risk-filter").value;

    if (search) params.set("search", search);
    if (method) params.set("payment_method", method);
    if (status) params.set("status", status);
    if (risk) params.set("risk_category", risk);

    return params.toString() ? `?${params}` : "";
}

// Only the most recent request may update the table, so a slow response
// for an older filter combination cannot overwrite a newer one.
let latestTransactionRequest = 0;

async function fetchTransactions() {
    const requestId = ++latestTransactionRequest;
    const query = buildTransactionQuery();
    const table = document.getElementById("transactions-table");

    let transactions;

    try {
        const response = await fetch(
            `${API_BASE}/api/transactions${query}`
        );

        if (!response.ok) {
            throw new Error("Unable to load transactions.");
        }

        transactions = await response.json();
    } catch (error) {
        if (requestId === latestTransactionRequest) {
            console.error(error);
            table.innerHTML = `
                <tr>
                    <td colspan="8">Unable to load transactions. Please try again.</td>
                </tr>
            `;
        }
        return;
    }

    if (requestId !== latestTransactionRequest) {
        return;
    }

    if (transactions.length === 0) {
        table.innerHTML = `
            <tr>
                <td colspan="8">${query
                    ? "No transactions match the selected filters."
                    : "No transactions found."}</td>
            </tr>
        `;
        return;
    }

    table.innerHTML = transactions.map(transaction => {
        const statusClass =
            transaction.status.toUpperCase() === "SUCCESS"
                ? "status-success"
                : "status-failed";

        const amount = new Intl.NumberFormat("en-IN", {
            style: "currency",
            currency: transaction.currency || "INR",
            maximumFractionDigits: 2
        }).format(transaction.transaction_amount);

        return `
            <tr>
                <td>${escapeHTML(transaction.transaction_id)}</td>
                <td>${escapeHTML(transaction.customer_id)}</td>
                <td>${escapeHTML(transaction.merchant_id)}</td>
                <td>${amount}</td>
                <td>${escapeHTML(transaction.payment_method)}</td>
                <td>
                    <span class="status-badge ${statusClass}">
                        ${escapeHTML(transaction.status)}
                    </span>
                </td>
                <td>${riskScoreMeter(transaction.risk_score, transaction.risk_category)}</td>
                <td>${riskBadge(transaction.risk_category)}</td>
            </tr>
        `;
    }).join("");
}


function escapeHTML(value) {
    return String(value ?? "").replace(/[&<>"']/g, character => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;"
    })[character]);
}

async function fetchSuspiciousTransactions() {
    const response = await fetch("/api/suspicious-transactions");

    if (!response.ok) {
        throw new Error("Unable to load suspicious transactions.");
    }

    const transactions = await response.json();
    const table = document.getElementById("suspicious-table");

    if (transactions.length === 0) {
        table.innerHTML = `
            <tr>
                <td colspan="6">No suspicious transactions detected.</td>
            </tr>
        `;
        return;
    }

    const sorted = [...transactions].sort(
        (a, b) => b.risk_score - a.risk_score
    );

    table.innerHTML = sorted.map(transaction => `
        <tr>
            <td>${escapeHTML(transaction.transaction_id)}</td>
            <td>${escapeHTML(transaction.customer_id)}</td>
            <td>${new Intl.NumberFormat("en-IN", {
                style: "currency",
                currency: transaction.currency || "INR"
            }).format(transaction.transaction_amount)}</td>
            <td>${riskScoreMeter(transaction.risk_score, transaction.risk_category)}</td>
            <td>${riskBadge(transaction.risk_category)}</td>
            <td class="risk-reasons">
                <ul>
                    ${transaction.risk_reasons.map(reason => `
                        <li>
                            <span class="reason-points">+${Number(reason.points)}</span>
                            ${escapeHTML(reason.description)}
                        </li>
                    `).join("")}
                </ul>
            </td>
        </tr>
    `).join("");
}


const RISK_ICONS = {
    LOW: "●",
    MEDIUM: "◆",
    HIGH: "▲",
    CRITICAL: "✖"
};

function riskClass(category) {
    return Object.hasOwn(RISK_ICONS, category)
        ? `risk-${category.toLowerCase()}`
        : "";
}

function riskBadge(category) {
    const label = String(category ?? "");
    const icon = RISK_ICONS[label] ?? "";

    return `
        <span class="risk-badge ${riskClass(label)}">
            <span class="risk-icon" aria-hidden="true">${icon}</span>
            ${escapeHTML(label)}
        </span>
    `;
}

function riskScoreMeter(score, category) {
    const value = Math.max(0, Math.min(100, Number(score) || 0));

    return `
        <div class="risk-meter ${riskClass(category)}"
             title="Risk score ${value} of 100 (${escapeHTML(category)})">
            <strong>${value}</strong>
            <div class="risk-meter-track" role="meter" aria-valuemin="0"
                 aria-valuemax="100" aria-valuenow="${value}"
                 aria-label="Risk score">
                <div class="risk-meter-fill" style="width: ${value}%"></div>
            </div>
        </div>
    `;
}


async function fetchRiskSummary() {
    const response = await fetch(`${API_BASE}/api/risk-summary`);

    if (!response.ok) {
        throw new Error("Unable to load risk summary.");
    }

    const summary = await response.json();

    document.getElementById("average-risk-score").textContent =
        `${Number(summary.average_risk_score || 0).toFixed(1)} / 100`;

    for (const { category, min_score, max_score } of summary.categories) {
        const count = summary.category_counts[category] || 0;
        const share = summary.total_transactions
            ? ((count / summary.total_transactions) * 100).toFixed(1)
            : "0.0";

        document.getElementById(`risk-count-${category}`).textContent =
            count.toLocaleString("en-IN");
        document.getElementById(`risk-range-${category}`).textContent =
            `Score ${min_score}–${max_score} · ${share}% of transactions`;
    }
}


async function refreshDashboard() {
    try {
        await Promise.all([
            fetchStats(),
            fetchTransactions(),
            fetchSuspiciousTransactions(),
            fetchRiskSummary()
        ]);
    } catch (error) {
        console.error(error);

        document.getElementById("transactions-table").innerHTML = `
            <tr>
                <td colspan="8">Unable to load dashboard data. Please refresh.</td>
            </tr>
        `;
    }
}


document.addEventListener("DOMContentLoaded", () => {
    for (const id of ["method-filter", "status-filter", "risk-filter"]) {
        document.getElementById(id)
            .addEventListener("change", fetchTransactions);
    }

    // Wait for a pause in typing before searching.
    let searchTimer;
    document.getElementById("search-filter")
        .addEventListener("input", () => {
            clearTimeout(searchTimer);
            searchTimer = setTimeout(fetchTransactions, 250);
        });

    document.getElementById("clear-filters")
        .addEventListener("click", () => {
            clearTimeout(searchTimer);
            for (const id of FILTER_IDS) {
                document.getElementById(id).value = "";
            }
            fetchTransactions();
        });

    refreshDashboard();
});
