"""Fixed reply sentences in the customer's language.

The model never writes these, so what we tell a customer about their order or
their money is always what the database says. "Refunded" is never said for a
refund that has not been paid.
"""

from app.decisions import Decision
from app.scope import StoredOrder

LANGUAGES = ("en", "bn", "banglish")

# Each entry is (English, Bangla, Banglish).
SENTENCES = {
    "order_status": (
        "Order {order_id} ({item}): {status}.",
        "অর্ডার {order_id} ({item}): {status}।",
        "Order {order_id} ({item}): {status}.",
    ),
    "which_order": (
        "Please send your request again with the order number. Your orders: {listed}.",
        "অর্ডার নম্বরসহ আপনার অনুরোধটি আবার পাঠান। আপনার অর্ডার: {listed}।",
        "Order number soho request ta abar pathan. Apnar order: {listed}.",
    ),
    "no_orders": (
        "We could not find an order for this number.",
        "এই নম্বরে আমরা কোনো অর্ডার খুঁজে পাইনি।",
        "Ei number e amra kono order khuje paini.",
    ),
    "not_found": (
        "We could not find that order for this number.",
        "এই নম্বরে ওই অর্ডারটি আমরা খুঁজে পাইনি।",
        "Ei number e oi order ta amra khuje paini.",
    ),
    "cancelled": (
        "Order {order_id} has been cancelled.",
        "অর্ডার {order_id} বাতিল করা হয়েছে।",
        "Order {order_id} cancel kora hoyeche.",
    ),
    "refund_processing": (
        "Your refund of BDT {amount} is being processed.",
        "আপনার {amount} টাকার রিফান্ড প্রক্রিয়াধীন।",
        "Apnar {amount} taka refund process hocche.",
    ),
    "refund_waiting": (
        "Your refund of BDT {amount} is waiting for approval.",
        "আপনার {amount} টাকার রিফান্ড অনুমোদনের অপেক্ষায় আছে।",
        "Apnar {amount} taka refund approval er opekkhay ache.",
    ),
    "refund_checked_by_person": (
        "A person from our team will check your refund.",
        "আমাদের একজন কর্মী আপনার রিফান্ডটি যাচাই করবেন।",
        "Amader ekjon apnar refund ta check korben.",
    ),
    "already_cancelled": (
        "Order {order_id} is already cancelled.",
        "অর্ডার {order_id} আগেই বাতিল করা হয়েছে।",
        "Order {order_id} age thekei cancel kora ache.",
    ),
    "cancel_refused": (
        "Order {order_id} is already {status}, so it cannot be cancelled.",
        "অর্ডার {order_id} ইতিমধ্যে {status}, তাই এটি আর বাতিল করা যাবে না।",
        "Order {order_id} already {status}, tai eta ar cancel kora jabe na.",
    ),
    "refuse_or_return": (
        "You can refuse the delivery or ask for a return.",
        "আপনি ডেলিভারি না নিতে পারেন, অথবা রিটার্নের অনুরোধ করতে পারেন।",
        "Apni delivery na nite paren, ba return er request korte paren.",
    ),
    "ask_return": (
        "You can ask for a return.",
        "আপনি রিটার্নের অনুরোধ করতে পারেন।",
        "Apni return er request korte paren.",
    ),
    "address_changed": (
        "The address for order {order_id} is now: {address}",
        "অর্ডার {order_id}-এর নতুন ঠিকানা: {address}",
        "Order {order_id} er notun thikana: {address}",
    ),
    "address_refused": (
        "Order {order_id} is already {status}, so the address cannot be changed.",
        "অর্ডার {order_id} ইতিমধ্যে {status}, তাই ঠিকানা আর পরিবর্তন করা যাবে না।",
        "Order {order_id} already {status}, tai thikana ar change kora jabe na.",
    ),
    "address_missing": (
        "Please send the full new address together with the order number {order_id}.",
        "অর্ডার নম্বর {order_id} সহ সম্পূর্ণ নতুন ঠিকানাটি পাঠান।",
        "Order number {order_id} soho puro notun thikana ta pathan.",
    ),
    "refund_pending": (
        "Your refund request for order {order_id} (BDT {amount}) is waiting for approval.",
        "অর্ডার {order_id}-এর {amount} টাকার রিফান্ডের অনুরোধ অনুমোদনের অপেক্ষায় আছে।",
        "Order {order_id} er {amount} taka refund request approval er opekkhay ache.",
    ),
    "refund_queued": (
        "Your refund of BDT {amount} for order {order_id} is being processed.",
        "অর্ডার {order_id}-এর {amount} টাকার রিফান্ড প্রক্রিয়াধীন।",
        "Order {order_id} er {amount} taka refund process hocche.",
    ),
    "send_photo": (
        "Please send a photo of the damage.",
        "ক্ষতিগ্রস্ত অংশের একটি ছবি পাঠান।",
        "Damage er ekta photo pathan.",
    ),
    "photo_got": (
        "We got your photo for order {order_id}.",
        "অর্ডার {order_id}-এর ছবিটি আমরা পেয়েছি।",
        "Order {order_id} er chobi ta amra peyechi.",
    ),
    "photo_person_looks": (
        "A person will look at it before deciding about your refund.",
        "রিফান্ডের সিদ্ধান্তের আগে আমাদের একজন কর্মী ছবিটি দেখবেন।",
        "Refund er shiddhanto neyar age amader ekjon chobi ta dekhben.",
    ),
    "photo_which_order": (
        "Please send the photo again with the order number. Your orders: {listed}.",
        "অর্ডার নম্বরসহ ছবিটি আবার পাঠান। আপনার অর্ডার: {listed}।",
        "Order number soho chobi ta abar pathan. Apnar order: {listed}.",
    ),
    "photo_unreadable": (
        "We could not open your photo. Please send it again. Our team has been told.",
        "আপনার ছবিটি আমরা খুলতে পারিনি। অনুগ্রহ করে আবার পাঠান। আমাদের টিমকে জানানো হয়েছে।",
        "Apnar chobi ta amra khulte parini. Doya kore abar pathan. Amader team ke janano hoyeche.",
    ),
    "photo_limit": (
        "We already have enough photos for order {order_id}.",
        "অর্ডার {order_id}-এর যথেষ্ট ছবি আমরা আগেই পেয়েছি।",
        "Order {order_id} er jothesto chobi amra agei peyechi.",
    ),
    "refund_exists": (
        "There is already a refund request for order {order_id}: {refund}.",
        "অর্ডার {order_id}-এর একটি রিফান্ডের অনুরোধ আগেই আছে: {refund}।",
        "Order {order_id} er ekta refund request age thekei ache: {refund}.",
    ),
    "refund_of_order": ("Refund: {refund}.", "রিফান্ড: {refund}।", "Refund: {refund}."),
    "refund_nothing_paid": (
        "Order {order_id} is cash on delivery and has not been delivered, so nothing has been paid.",
        "অর্ডার {order_id} ক্যাশ অন ডেলিভারি এবং ডেলিভারি হয়নি, তাই কোনো টাকা নেওয়া হয়নি।",
        "Order {order_id} cash on delivery, delivery hoyni, tai kono taka neya hoyni.",
    ),
    "refund_no_change_of_mind": (
        "These items cannot be returned for a change of mind. If something arrived damaged or expired, send us a message about it.",
        "মত পরিবর্তনের কারণে এই পণ্য ফেরত নেওয়া যায় না। পণ্য নষ্ট বা মেয়াদোত্তীর্ণ পেলে আমাদের জানান।",
        "Mot bodlale ei jinish ferot neya jay na. Noshto ba expired jinish pele amader janan.",
    ),
    "refund_not_delivered": (
        "Order {order_id} has not been delivered yet, so a person from our team will check your request.",
        "অর্ডার {order_id} এখনো ডেলিভারি হয়নি, তাই আমাদের একজন কর্মী আপনার অনুরোধটি দেখবেন।",
        "Order {order_id} ekhono delivery hoyni, tai amader ekjon apnar request ta dekhben.",
    ),
    "can_cancel": (
        "If you no longer want it, you can ask us to cancel it.",
        "আর না চাইলে অর্ডারটি বাতিলের অনুরোধ করতে পারেন।",
        "Ar na chaile order ta cancel er request korte paren.",
    ),
    "handover": (
        "I have passed your message to our team. A person will contact you on this number.",
        "আপনার বার্তাটি আমাদের টিমের কাছে পাঠানো হয়েছে। একজন কর্মী এই নম্বরে আপনার সাথে যোগাযোগ করবেন।",
        "Apnar message amader team er kache pathano hoyeche. Ekjon ei number e apnar sathe jogajog korben.",
    ),
    "handover_check": (
        "I cannot do this automatically. A person from our team will check it and contact you on this number.",
        "এটি আমি স্বয়ংক্রিয়ভাবে করতে পারছি না। আমাদের একজন কর্মী যাচাই করে এই নম্বরে যোগাযোগ করবেন।",
        "Eta ami automatically korte parchi na. Amader ekjon check kore ei number e jogajog korben.",
    ),
    "superseded": (
        "We had already received a newer message from you, so we did not act on this one. If you still want this, please send it again.",
        "আপনার আরও নতুন একটি বার্তা আমরা আগেই পেয়েছি, তাই এই অনুরোধটি কার্যকর করা হয়নি। এখনো চাইলে আবার পাঠান।",
        "Apnar aro notun ekta message amra agei peyechi, tai eta kora hoyni. Ekhono chaile abar pathan.",
    ),
    "unclear": (
        "Sorry, I did not understand. Do you want to check an order, cancel it, change the address, or ask for a refund?",
        "দুঃখিত, বুঝতে পারিনি। আপনি কি অর্ডারের অবস্থা জানতে, বাতিল করতে, ঠিকানা পরিবর্তন করতে, নাকি রিফান্ড চাইতে চান?",
        "Sorry, bujhte parini. Apni ki order er obostha jante, cancel korte, thikana change korte, naki refund chaite chan?",
    ),
    "answer": ("", "", ""),  # the checked policy answer is the whole reply
    "off_topic": (
        "I can only help with this shop: your orders, cancelling, changing an address, refunds and our policies.",
        "আমি শুধু এই দোকানের বিষয়ে সাহায্য করতে পারি: আপনার অর্ডার, বাতিল, ঠিকানা পরিবর্তন, রিফান্ড ও আমাদের নীতিমালা।",
        "Ami shudhu ei dokaner bishoye sahajjo korte pari: apnar order, cancel, thikana change, refund ar amader policy.",
    ),
    "voice_too_long": (
        "Your voice message is too long. Please send one under 2 minutes, or type your message.",
        "আপনার ভয়েস মেসেজটি বেশি লম্বা। অনুগ্রহ করে ২ মিনিটের কম একটি পাঠান, অথবা লিখে পাঠান।",
        "Apnar voice message ta beshi lomba. Doya kore 2 minute er kom ekta pathan, othoba likhe pathan.",
    ),
    "voice_unheard": (
        "We could not understand your voice message. Please type it. Our team has been told, and a person will contact you on this number.",
        "আপনার ভয়েস মেসেজটি আমরা বুঝতে পারিনি। অনুগ্রহ করে লিখে পাঠান। আমাদের টিমকে জানানো হয়েছে, একজন কর্মী এই নম্বরে আপনার সাথে যোগাযোগ করবেন।",
        "Apnar voice message ta amra bujhte parini. Doya kore likhe pathan. Amader team ke janano hoyeche, ekjon ei number e jogajog korben.",
    ),
}

# Put in front of the reply to a voice message.
HEARD = ('I heard: "{words}"', 'আমি শুনেছি: "{words}"', 'Ami shunechi: "{words}"')
MAX_HEARD = 200  # characters shown back

ORDER_STATUS = {
    "placed": ("placed", "গ্রহণ করা হয়েছে", "order neya hoyeche"),
    "packed": ("packed", "প্যাক করা হয়েছে", "pack kora hoyeche"),
    "shipped": ("shipped", "পাঠানো হয়েছে", "pathano hoyeche"),
    "delivered": ("delivered", "ডেলিভারি করা হয়েছে", "delivery hoye geche"),
    "cancelled": ("cancelled", "বাতিল করা হয়েছে", "cancel kora hoyeche"),
}

REFUND_STATE = {
    "pending_approval": ("waiting for approval", "অনুমোদনের অপেক্ষায়", "approval er opekkhay"),
    "approved": ("being processed", "প্রক্রিয়াধীন", "process hocche"),
    "sending": ("being processed", "প্রক্রিয়াধীন", "process hocche"),
    "succeeded": ("paid", "পরিশোধ করা হয়েছে", "taka pathano hoyeche"),
    "rejected": ("declined", "অনুমোদন হয়নি", "approve hoyni"),
    "needs_review": ("being checked by a person", "একজন কর্মী যাচাই করছেন", "ekjon check korchen"),
}


def heard(words: str, language: str) -> str:
    shown = words if len(words) <= MAX_HEARD else words[:MAX_HEARD].rstrip() + "…"
    return HEARD[LANGUAGES.index(language)].format(words=shown)


def render(
    decision: Decision,
    language: str,
    order: StoredOrder | None,
    refund_state: str | None,
    answer: str = "",
) -> str:
    """The reply: the decision's sentences, then a checked policy answer if any."""
    column = LANGUAGES.index(language)
    values = {
        "order_id": decision.order_id,
        "listed": ", ".join(decision.listed),
        "address": decision.new_address,
        "refund": REFUND_STATE[refund_state][column] if refund_state else "",
    }
    if order:
        values["item"] = order.item or "item"
        values["status"] = ORDER_STATUS[order.status][column] if order.status else ""
        values["amount"] = order.total_bdt

    keys = [decision.outcome, *decision.also]
    if decision.outcome == "order_status" and refund_state:
        keys.append("refund_of_order")
    sentences = [SENTENCES[key][column].format(**values) for key in keys]
    return " ".join(part for part in [*sentences, answer] if part)
