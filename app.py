from flask import Flask, request, jsonify
from enum import Enum
from dataclasses import dataclass, field
from collections import defaultdict
from typing import Dict, List
import uuid
from flask_cors import CORS   # add this


app = Flask(__name__)
CORS(app)                     # add this right after app = Flask(__name__)


# ─── Enums & Models ──────────────────────────────────────

class SplitType(Enum):
    EQUAL = "equal"
    EXACT = "exact"
    PERCENTAGE = "percentage"
    SHARE = "share"


@dataclass
class User:
    user_id: str
    name: str
    email: str


@dataclass
class Split:
    user_id: str
    value: float = 0


@dataclass
class Expense:
    expense_id: str
    group_id: str
    paid_by: str
    total_amount: float
    split_type: SplitType
    splits: List[Split]
    description: str
    is_deleted: bool = False


@dataclass
class Group:
    group_id: str
    name: str
    currency: str
    member_ids: List[str]
    expense_ids: List[str] = field(default_factory=list)


# ─── Split Calculator ────────────────────────────────────

class SplitCalculator:
    def calculate(self, expense: Expense) -> Dict[str, float]:
        splits = expense.splits
        total = expense.total_amount

        if expense.split_type == SplitType.EQUAL:
            share = round(total / len(splits), 2)
            return {s.user_id: share for s in splits}

        if expense.split_type == SplitType.EXACT:
            assert abs(sum(s.value for s in splits) - total) < 0.01
            return {s.user_id: s.value for s in splits}

        if expense.split_type == SplitType.PERCENTAGE:
            assert abs(sum(s.value for s in splits) - 100) < 0.01
            return {s.user_id: round(s.value / 100 * total, 2) for s in splits}

        if expense.split_type == SplitType.SHARE:
            total_shares = sum(s.value for s in splits)
            return {s.user_id: round(s.value / total_shares * total, 2) for s in splits}


# ─── Balance Manager ─────────────────────────────────────

class BalanceManager:
    def __init__(self):
        # balances[group_id][user_a][user_b] = X → A owes B X
        self.balances = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))

    def _add(self, group_id, debtor, creditor, amount):
        self.balances[group_id][debtor][creditor] += amount
        self.balances[group_id][creditor][debtor] -= amount

    def apply_expense(self, expense, share_map):
        payer = expense.paid_by
        for user_id, amount in share_map.items():
            if user_id != payer:
                self._add(expense.group_id, user_id, payer, amount)

    def reverse_expense(self, expense, share_map):
        payer = expense.paid_by
        for user_id, amount in share_map.items():
            if user_id != payer:
                self._add(expense.group_id, user_id, payer, -amount)

    def settle(self, group_id, payer, payee, amount):
        self._add(group_id, payee, payer, amount)

    def group_balances(self, group_id, user_id):
        return dict(self.balances[group_id][user_id])

    def net_balance(self, user_id, group_ids):
        net = defaultdict(float)
        for gid in group_ids:
            for other, amt in self.balances[gid][user_id].items():
                net[other] += amt
        return dict(net)


# ─── Service ─────────────────────────────────────────────

class SplitwiseService:
    def __init__(self):
        self.users: Dict[str, User] = {}
        self.groups: Dict[str, Group] = {}
        self.expenses: Dict[str, Expense] = {}
        self.calc = SplitCalculator()
        self.bm = BalanceManager()

    def add_user(self, name, email):
        u = User(str(uuid.uuid4()), name, email)
        self.users[u.user_id] = u
        return u

    def create_group(self, name, currency, member_ids):
        g = Group(str(uuid.uuid4()), name, currency, member_ids)
        self.groups[g.group_id] = g
        return g

    def add_member(self, group_id, user_id):
        if user_id not in self.groups[group_id].member_ids:
            self.groups[group_id].member_ids.append(user_id)

    def add_expense(self, group_id, paid_by, total, split_type, splits, desc):
        e = Expense(str(uuid.uuid4()), group_id, paid_by, total,
                    SplitType(split_type), splits, desc)
        share_map = self.calc.calculate(e)
        self.expenses[e.expense_id] = e
        self.groups[group_id].expense_ids.append(e.expense_id)
        self.bm.apply_expense(e, share_map)
        return e

    def edit_expense(self, expense_id, total, split_type, splits, desc):
        e = self.expenses[expense_id]
        old_share = self.calc.calculate(e)
        self.bm.reverse_expense(e, old_share)

        e.total_amount = total
        e.split_type = SplitType(split_type)
        e.splits = splits
        e.description = desc

        new_share = self.calc.calculate(e)
        self.bm.apply_expense(e, new_share)
        return e

    def delete_expense(self, expense_id):
        e = self.expenses[expense_id]
        if e.is_deleted:
            return
        share = self.calc.calculate(e)
        self.bm.reverse_expense(e, share)
        e.is_deleted = True

    def settle(self, group_id, payer, payee, amount):
        self.bm.settle(group_id, payer, payee, amount)

    def list_expenses(self, group_id):
        return [self.expenses[eid] for eid in self.groups[group_id].expense_ids
                if not self.expenses[eid].is_deleted]


svc = SplitwiseService()


# ─── Helpers ─────────────────────────────────────────────

def expense_to_dict(e):
    return {
        "expense_id": e.expense_id,
        "group_id": e.group_id,
        "paid_by": e.paid_by,
        "total_amount": e.total_amount,
        "split_type": e.split_type.value,
        "splits": [{"user_id": s.user_id, "value": s.value} for s in e.splits],
        "description": e.description,
    }


def parse_splits(splits_json):
    return [Split(s["user_id"], s.get("value", 0)) for s in splits_json]


# ─── Routes ──────────────────────────────────────────────

@app.route("/users", methods=["POST"])
def create_user():
    data = request.json
    u = svc.add_user(data["name"], data["email"])
    return jsonify(u.__dict__), 201


@app.route("/groups", methods=["POST"])
def create_group():
    data = request.json
    g = svc.create_group(data["name"], data["currency"], data["member_ids"])
    return jsonify(g.__dict__), 201


@app.route("/groups/<group_id>/members", methods=["POST"])
def add_member(group_id):
    svc.add_member(group_id, request.json["user_id"])
    return jsonify(svc.groups[group_id].__dict__), 200


@app.route("/groups/<group_id>/expenses", methods=["POST"])
def add_expense(group_id):
    data = request.json
    e = svc.add_expense(
        group_id,
        data["paid_by"],
        data["total_amount"],
        data["split_type"],
        parse_splits(data["splits"]),
        data.get("description", "")
    )
    return jsonify(expense_to_dict(e)), 201


@app.route("/expenses/<expense_id>", methods=["PUT"])
def edit_expense(expense_id):
    data = request.json
    e = svc.edit_expense(
        expense_id,
        data["total_amount"],
        data["split_type"],
        parse_splits(data["splits"]),
        data.get("description", "")
    )
    return jsonify(expense_to_dict(e)), 200


@app.route("/expenses/<expense_id>", methods=["DELETE"])
def delete_expense(expense_id):
    svc.delete_expense(expense_id)
    return "", 204


@app.route("/groups/<group_id>/settlements", methods=["POST"])
def settle(group_id):
    data = request.json
    svc.settle(group_id, data["payer_id"], data["payee_id"], data["amount"])
    return jsonify({"status": "ok"}), 201


@app.route("/groups/<group_id>/balances", methods=["GET"])
def group_balances(group_id):
    result = {}
    for uid in svc.groups[group_id].member_ids:
        result[uid] = svc.bm.group_balances(group_id, uid)
    return jsonify(result), 200


@app.route("/users/<user_id>/balances", methods=["GET"])
def user_net_balance(user_id):
    group_ids = [g.group_id for g in svc.groups.values() if user_id in g.member_ids]
    return jsonify(svc.bm.net_balance(user_id, group_ids)), 200


@app.route("/groups/<group_id>/expenses", methods=["GET"])
def list_expenses(group_id):
    return jsonify([expense_to_dict(e) for e in svc.list_expenses(group_id)]), 200


if __name__ == "__main__":
    app.run(debug=True, port=5000)