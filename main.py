import os
import time
import asyncio
import sqlite3
import logging
import discord

from discord.ext import commands, tasks

# ==========================================
# ALORA TICKET BOT
# ==========================================

TOKEN = os.getenv("DISCORD_TOKEN")

PREFIX = "!"

PANEL_CHANNEL_ID = 1581183584402808992
LOG_CHANNEL_ID = 1581192050429141034
TICKET_CATEGORY_ID = 1581183400910393346

IMAGE_FILE = "ticket_banner.png"

ROLE_IDS = {
    "owner": 1581170552440234025,
    "co_owner": 1581279213665783930,
    "developer": 1583387552558354494,
    "moderator": 1585979667255656478,
    "staff_manager": 1587067242422468799,
    "head_staff_girls": 1587067124281643120,
    "head_staff_boys": 1585983263649046652,
    "verification_manager": 1581182851397718126,
    "admin_boys": 1581179796413612093,
    "admin_girls": 1581253934515879956,
}

STAFF_ROLES = set(ROLE_IDS.values())

VERIFICATION_TYPE = "توثيق البنات"

TICKET_TYPES = [
    "شكوى عن عضو",
    "شكوى عن اداري",
    "استلام رتبة مستحقة",
    "طلب شراكة مع سيرفر آخر",
    "طلب استفسار",
    VERIFICATION_TYPE,
]

TIMEOUT = 12 * 60 * 60      # مهلة رد العضو
COOLDOWN = 30 * 60          # بين كل تكت وتكت لنفس الشخص

# في Railway يتعبى هذا المتغير تلقائياً إذا أضفت Volume
DATA_DIR = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", ".")
DB_PATH = os.path.join(DATA_DIR, "tickets.db")

# التكتات اللي جاري إغلاقها (يمنع تكرار الحذف)
closing = set()

logging.basicConfig(level=logging.INFO)

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True

bot = commands.Bot(
    command_prefix=PREFIX,
    intents=intents,
    help_command=None
)

# ==========================================
# DATABASE
# ==========================================

db = sqlite3.connect(DB_PATH)

db.execute("""
CREATE TABLE IF NOT EXISTS tickets (
    channel_id INTEGER PRIMARY KEY,
    guild_id INTEGER,
    opener_id INTEGER,
    category TEXT,
    claimed_by INTEGER,
    last_user_message REAL
)
""")

# أعمدة جديدة (تنضاف حتى لو قاعدة البيانات قديمة)
columns = {row[1] for row in db.execute("PRAGMA table_info(tickets)")}

if "awaiting_member" not in columns:
    db.execute(
        "ALTER TABLE tickets ADD COLUMN awaiting_member INTEGER DEFAULT 0"
    )

if "locked" not in columns:
    db.execute("ALTER TABLE tickets ADD COLUMN locked INTEGER DEFAULT 0")

db.execute("""
CREATE TABLE IF NOT EXISTS ticket_members (
    channel_id INTEGER,
    member_id INTEGER,
    PRIMARY KEY(channel_id, member_id)
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value INTEGER
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS cooldowns (
    guild_id INTEGER,
    user_id INTEGER,
    opened_at REAL,
    PRIMARY KEY(guild_id, user_id)
)
""")

db.execute("INSERT OR IGNORE INTO settings(name, value) VALUES('counter', 0)")
db.commit()


def next_number():
    db.execute("UPDATE settings SET value = value + 1 WHERE name = 'counter'")
    number = db.execute(
        "SELECT value FROM settings WHERE name = 'counter'"
    ).fetchone()[0]
    db.commit()
    return number


def get_ticket(channel_id):
    row = db.execute("""
    SELECT channel_id, guild_id, opener_id, category, claimed_by,
           last_user_message, awaiting_member, locked
    FROM tickets
    WHERE channel_id = ?
    """, (channel_id,)).fetchone()

    if not row:
        return None

    keys = (
        "channel_id", "guild_id", "opener_id", "category",
        "claimed_by", "last_user_message", "awaiting_member", "locked"
    )
    return dict(zip(keys, row))


def set_field(channel_id, field, value):
    # field يأتي من الكود فقط، ليس من المستخدم
    db.execute(
        f"UPDATE tickets SET {field} = ? WHERE channel_id = ?",
        (value, channel_id)
    )
    db.commit()


def save_ticket(channel, opener, category):
    # awaiting_member = 1: ننتظر العضو يكتب سبب التكت
    db.execute("""
    INSERT INTO tickets (
        channel_id, guild_id, opener_id, category,
        claimed_by, last_user_message, awaiting_member, locked
    )
    VALUES (?, ?, ?, ?, NULL, ?, 1, 0)
    """, (channel.id, channel.guild.id, opener.id, category, time.time()))
    db.commit()


def delete_ticket_data(channel_id):
    db.execute("DELETE FROM tickets WHERE channel_id = ?", (channel_id,))
    db.execute(
        "DELETE FROM ticket_members WHERE channel_id = ?", (channel_id,)
    )
    db.commit()


def add_ticket_member(channel_id, member_id):
    db.execute(
        "INSERT OR IGNORE INTO ticket_members VALUES (?, ?)",
        (channel_id, member_id)
    )
    db.commit()


def get_ticket_members(channel_id):
    rows = db.execute(
        "SELECT member_id FROM ticket_members WHERE channel_id = ?",
        (channel_id,)
    ).fetchall()
    return [row[0] for row in rows]


def cooldown_left(guild_id, user_id):
    row = db.execute(
        "SELECT opened_at FROM cooldowns WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id)
    ).fetchone()

    if not row:
        return 0

    return max(0, COOLDOWN - (time.time() - row[0]))


def start_cooldown(guild_id, user_id):
    db.execute(
        "INSERT OR REPLACE INTO cooldowns VALUES (?, ?, ?)",
        (guild_id, user_id, time.time())
    )
    db.commit()


def clear_cooldown(guild_id, user_id):
    db.execute(
        "DELETE FROM cooldowns WHERE guild_id = ? AND user_id = ?",
        (guild_id, user_id)
    )
    db.commit()


# ==========================================
# PERMISSIONS
# ==========================================

def is_admin(member):
    return member.guild_permissions.administrator


def has_role(member, roles):
    return any(role.id in roles for role in member.roles)


def ticket_roles(category):
    """الرتب اللي تشوف التكت قبل الاستلام"""
    if category == VERIFICATION_TYPE:
        return {ROLE_IDS["verification_manager"], ROLE_IDS["owner"]}
    return STAFF_ROLES


def is_supervisor(member, category):
    """يتحكم بالتكت حتى لو غيره استلمه"""
    if is_admin(member):
        return True

    # الأونر في توثيق البنات
    return (
        category == VERIFICATION_TYPE
        and has_role(member, {ROLE_IDS["owner"]})
    )


def is_staff(member):
    return is_admin(member) or has_role(member, STAFF_ROLES)


def can_manage(member, ticket):
    if not ticket:
        return False

    if is_supervisor(member, ticket["category"]):
        return True

    if ticket["claimed_by"] is not None:
        return member.id == ticket["claimed_by"]

    return has_role(member, ticket_roles(ticket["category"]))


def deny_reason(member, channel_id):
    """يرجع سبب المنع، أو None إذا مسموح"""
    ticket = get_ticket(channel_id)

    if not is_staff(member):
        return f"ما تقدر تستخدم الزر {member.mention}"

    if not ticket:
        return "هذا الروم ليس تكت."

    if channel_id in closing:
        return "التكت قاعد يتسكر."

    if not can_manage(member, ticket):
        if ticket["claimed_by"] is not None:
            return "هذا التكت مستلم من إداري آخر."
        return "ما عندك صلاحية على هذا النوع من التكتات."

    return None


def full_access():
    return discord.PermissionOverwrite(
        view_channel=True,
        send_messages=True,
        read_message_history=True,
        attach_files=True,
        embed_links=True
    )


async def find_member(guild, member_id):
    member = guild.get_member(member_id)

    if member:
        return member

    try:
        return await guild.fetch_member(member_id)
    except discord.NotFound:
        return None


async def build_overwrites(guild, category, opener_id,
                           claimed_by=None, extra_ids=(), locked=False):
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False)
    }

    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True,
            manage_messages=True,
            attach_files=True,
            embed_links=True
        )

    allowed_roles = ticket_roles(category)

    for role_id in STAFF_ROLES:
        role = guild.get_role(role_id)

        if not role:
            continue

        # بعد الاستلام تختفي عن كل الرتب
        # (أصحاب Administrator يشوفونها دائماً من ديسكورد نفسه)
        owner_keeps = (
            category == VERIFICATION_TYPE
            and role_id == ROLE_IDS["owner"]
        )

        if owner_keeps or (claimed_by is None and role_id in allowed_roles):
            overwrites[role] = full_access()
        else:
            overwrites[role] = discord.PermissionOverwrite(view_channel=False)

    for member_id in {opener_id, claimed_by, *extra_ids}:
        if member_id is None:
            continue

        member = await find_member(guild, member_id)

        if member:
            overwrites[member] = full_access()

    if locked:
        for target, overwrite in overwrites.items():
            if target != guild.me and overwrite.view_channel:
                overwrite.send_messages = False

    return overwrites


async def apply_permissions(channel):
    """تحديث كل الصلاحيات بطلب واحد (أسرع بكثير)"""
    ticket = get_ticket(channel.id)

    if not ticket:
        return

    overwrites = await build_overwrites(
        channel.guild,
        ticket["category"],
        ticket["opener_id"],
        claimed_by=ticket["claimed_by"],
        extra_ids=get_ticket_members(channel.id),
        locked=bool(ticket["locked"])
    )

    await channel.edit(overwrites=overwrites)


async def set_locked(channel, locked):
    set_field(channel.id, "locked", int(locked))
    await apply_permissions(channel)


# ==========================================
# CLAIM / UNCLAIM / ADD
# ==========================================

async def claim_ticket(channel, member):
    ticket = get_ticket(channel.id)

    if not ticket:
        return False, "هذا الروم ليس تكت."

    if ticket["claimed_by"] is not None:
        return False, "التكت مستلم بالفعل."

    # نحفظ الاستلام قبل أي انتظار عشان ما يستلمه اثنين
    set_field(channel.id, "claimed_by", member.id)

    try:
        await apply_permissions(channel)
    except discord.HTTPException:
        set_field(channel.id, "claimed_by", None)
        logging.exception("فشل استلام التكت")
        return False, "فشل الاستلام، تأكد من صلاحيات البوت."

    return True, f"تم استلام التكت بواسطة {member.mention}"


async def unclaim_ticket(channel, member):
    ticket = get_ticket(channel.id)

    if not ticket:
        return False, "هذا الروم ليس تكت."

    if ticket["claimed_by"] is None:
        return False, "التكت غير مستلم."

    if not (
        is_supervisor(member, ticket["category"])
        or ticket["claimed_by"] == member.id
    ):
        return False, "ما تقدر تلغي مطالبة إداري آخر."

    set_field(channel.id, "claimed_by", None)

    try:
        await apply_permissions(channel)
    except discord.HTTPException:
        set_field(channel.id, "claimed_by", ticket["claimed_by"])
        logging.exception("فشل إلغاء المطالبة")
        return False, "فشل الإلغاء، تأكد من صلاحيات البوت."

    return True, "تم إلغاء المطالبة ورجع التكت للإدارة."


async def add_to_ticket(channel, member):
    await channel.set_permissions(member, overwrite=full_access())
    add_ticket_member(channel.id, member.id)
    return f"تمت إضافة {member.mention} إلى التكت."


# ==========================================
# CLOSE TICKET
# ==========================================

async def send_log(channel, ticket, reason, closed_by):
    log_channel = channel.guild.get_channel(LOG_CHANNEL_ID)

    if log_channel is None:
        log_channel = await bot.fetch_channel(LOG_CHANNEL_ID)

    embed = discord.Embed(
        title="سجل التكت | Alora",
        color=discord.Color.from_rgb(115, 0, 35)
    )
    embed.add_field(
        name="تم فتح التيكت بواسطة",
        value=f"<@{ticket['opener_id']}>",
        inline=False
    )
    embed.add_field(name="السبب", value=ticket["category"], inline=False)
    embed.add_field(
        name="تم استلام التيكت",
        value=(
            f"<@{ticket['claimed_by']}>"
            if ticket["claimed_by"]
            else "لم يتم استلام التيكت"
        ),
        inline=False
    )

    embed.add_field(
        name="تم إغلاق التيكت بواسطة",
        value=closed_by.mention if closed_by else "إغلاق تلقائي",
        inline=False
    )
    embed.add_field(name="سبب الإغلاق", value=reason, inline=False)

    await log_channel.send(embed=embed)


async def close_ticket(channel, automatic=False,
                       reason="انتهت مهلة رد العضو", closed_by=None):
    ticket = get_ticket(channel.id)

    if not ticket or channel.id in closing:
        return

    closing.add(channel.id)

    try:
        await set_locked(channel, True)

        if automatic:
            await channel.send(
                "انتهت مهلة عدم رد العضو لمدة 12 ساعة، "
                "سيتم إغلاق التكت."
            )

        await channel.send("سيتم حذف التيكت خلال")

        for number in ["3", "2", "1"]:
            await channel.send(number)
            await asyncio.sleep(1)

        # فشل السجل ما يمنع الحذف
        try:
            await send_log(channel, ticket, reason, closed_by)
        except discord.HTTPException:
            logging.exception("تعذر إرسال سجل التكت %s", channel.id)

        await channel.delete(reason="Alora ticket closed")

        # نمسح البيانات فقط بعد نجاح الحذف
        delete_ticket_data(channel.id)

    except discord.NotFound:
        delete_ticket_data(channel.id)

    except discord.HTTPException:
        logging.exception("حدث خطأ أثناء إغلاق التكت %s", channel.id)

        # نفك القفل ونعيد المهلة عشان ما يعلق أو يتكرر كل دقيقة
        set_field(channel.id, "last_user_message", time.time())

        try:
            await set_locked(channel, False)
        except discord.HTTPException:
            logging.exception("تعذر فك قفل التكت %s", channel.id)

    finally:
        closing.discard(channel.id)


# ==========================================
# CREATE TICKET
# ==========================================

async def create_ticket(interaction, category):
    guild = interaction.guild
    opener = interaction.user

    # الأونر وأصحاب Administrator بدون مهلة
    exempt = is_admin(opener) or has_role(opener, {ROLE_IDS["owner"]})

    left = 0 if exempt else cooldown_left(guild.id, opener.id)

    if left:
        minutes = int(left // 60) + 1
        return await interaction.followup.send(
            f"تقدر تفتح تكت جديد بعد {minutes} دقيقة.",
            ephemeral=True
        )

    # نبدأ المهلة قبل الإنشاء عشان ما ينفتح تكتين بنفس اللحظة
    start_cooldown(guild.id, opener.id)

    try:
        overwrites = await build_overwrites(guild, category, opener.id)

        parent = guild.get_channel(TICKET_CATEGORY_ID)

        if parent is None:
            logging.error("الكاتاقوري %s غير موجود", TICKET_CATEGORY_ID)
            clear_cooldown(guild.id, opener.id)
            return await interaction.followup.send(
                "تعذر فتح التكت، بلغ الإدارة.",
                ephemeral=True
            )

        channel = await guild.create_text_channel(
            name=f"ticket-{next_number()}",
            category=parent,
            overwrites=overwrites,
            reason=f"Ticket opened by {opener}"
        )
    except discord.HTTPException:
        clear_cooldown(guild.id, opener.id)
        logging.exception("فشل إنشاء التكت")
        return await interaction.followup.send(
            "تعذر فتح التكت، بلغ الإدارة.",
            ephemeral=True
        )

    save_ticket(channel, opener, category)

    if category == VERIFICATION_TYPE:
        mention_keys = ["verification_manager"]
        text = (
            "ارحبي تفضلي، انتظري مسؤولة التوثيق لين تجيك\n"
        )
    else:
        mention_keys = ["admin_girls", "admin_boys"]
        text = (
            "ارحب/ي تفضل/ي تكلم/ي عن سبب التيكت "
            "و انتظر/ي الادارة لين يجون\n"
        )

    roles = [guild.get_role(ROLE_IDS[key]) for key in mention_keys]
    roles = [role for role in roles if role]

    await channel.send(
        text + " ".join(role.mention for role in roles),
        view=TicketControlView(),
        # ما يتمنشن إلا الرتب المحددة
        allowed_mentions=discord.AllowedMentions(
            everyone=False, users=False, roles=roles
        )
    )

    await interaction.followup.send(
        f"تم فتح تكتك: {channel.mention}",
        ephemeral=True
    )


# ==========================================
# PANEL SELECT MENU
# ==========================================

class PanelSelect(discord.ui.Select):

    def __init__(self):
        options = [
            discord.SelectOption(label=category, value=category)
            for category in TICKET_TYPES
        ]

        super().__init__(
            placeholder="خيارات التيكت من هنا 📩",
            options=options,
            min_values=1,
            max_values=1,
            custom_id="alora_panel_select"
        )

    async def callback(self, interaction):
        category = self.values[0]

        await interaction.response.defer(ephemeral=True, thinking=True)
        await create_ticket(interaction, category)

        # تصفير القائمة عشان يقدر يختار نفس الخيار مرة ثانية
        try:
            await interaction.message.edit(view=PanelView())
        except discord.HTTPException:
            pass


class PanelView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(PanelSelect())


# ==========================================
# TICKET BUTTONS
# ==========================================

class ClaimButton(discord.ui.Button):

    def __init__(self):
        super().__init__(
            label="استلام",
            style=discord.ButtonStyle.success,
            custom_id="alora_claim"
        )

    async def callback(self, interaction):
        reason = deny_reason(interaction.user, interaction.channel_id)

        if reason:
            return await interaction.response.send_message(
                reason, ephemeral=True
            )

        await interaction.response.defer(ephemeral=True, thinking=True)

        success, message = await claim_ticket(
            interaction.channel, interaction.user
        )

        await interaction.followup.send(message, ephemeral=True)


class OptionsButton(discord.ui.Button):

    def __init__(self):
        super().__init__(
            label="خيارات التيكت",
            style=discord.ButtonStyle.secondary,
            custom_id="alora_options"
        )

    async def callback(self, interaction):
        reason = deny_reason(interaction.user, interaction.channel_id)

        if reason:
            return await interaction.response.send_message(
                reason, ephemeral=True
            )

        await interaction.response.send_message(
            "اختاري الإجراء:",
            view=TicketOptionsView(),
            ephemeral=True
        )


class TicketControlView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(ClaimButton())
        self.add_item(OptionsButton())


# ==========================================
# ADD MEMBER MENU
# ==========================================

class AddMemberSelect(discord.ui.UserSelect):

    def __init__(self):
        super().__init__(
            placeholder="اختاري العضو",
            min_values=1,
            max_values=1
        )

    async def callback(self, interaction):
        reason = deny_reason(interaction.user, interaction.channel_id)

        if reason:
            return await interaction.response.send_message(
                reason, ephemeral=True
            )

        await interaction.response.defer(ephemeral=True, thinking=True)

        member = self.values[0]

        if not isinstance(member, discord.Member):
            member = await find_member(interaction.guild, member.id)

        if member is None:
            return await interaction.followup.send(
                "العضو غير موجود في السيرفر.", ephemeral=True
            )

        message = await add_to_ticket(interaction.channel, member)
        await interaction.followup.send(message, ephemeral=True)


class AddMemberView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=120)
        self.add_item(AddMemberSelect())


# ==========================================
# CLOSE REASON
# ==========================================

class CloseReasonModal(discord.ui.Modal):

    def __init__(self, confirm_view=None):
        super().__init__(title="إغلاق التكت", timeout=300)
        self.confirm_view = confirm_view
        self.reason = discord.ui.TextInput(
            label="سبب الإغلاق",
            style=discord.TextStyle.paragraph,
            placeholder="اكتب/ي السبب هنا",
            required=True,
            max_length=1000
        )
        self.add_item(self.reason)

    async def on_submit(self, interaction):
        # نتأكد مرة ثانية: ممكن شي تغير وهو يكتب
        denied = deny_reason(interaction.user, interaction.channel_id)
        view = self.confirm_view

        if not denied and view and view.used:
            denied = "تم التعامل مع طلب الإغلاق من قبل."

        if denied:
            return await interaction.response.send_message(
                denied, ephemeral=True
            )

        if view:
            view.used = True
            view.stop()

        await interaction.response.send_message("سيتم إغلاق التكت.")

        if view and view.message:
            try:
                await view.message.edit(view=None)
            except discord.HTTPException:
                pass

        await close_ticket(
            interaction.channel,
            reason=self.reason.value,
            closed_by=interaction.user
        )


# ==========================================
# TICKET OPTIONS
# ==========================================

class TicketOptionsView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=180)

    async def interaction_check(self, interaction):
        reason = deny_reason(interaction.user, interaction.channel_id)

        if reason:
            await interaction.response.send_message(reason, ephemeral=True)
            return False

        return True

    @discord.ui.button(
        label="إلغاء المطالبة",
        style=discord.ButtonStyle.secondary
    )
    async def unclaim(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)

        success, message = await unclaim_ticket(
            interaction.channel, interaction.user
        )

        await interaction.followup.send(message, ephemeral=True)

    @discord.ui.button(
        label="إضافة عضو إلى التيكت",
        style=discord.ButtonStyle.primary
    )
    async def add_member(self, interaction, button):
        await interaction.response.send_message(
            "اختاري العضو:",
            view=AddMemberView(),
            ephemeral=True
        )

    @discord.ui.button(
        label="إغلاق مباشرة",
        style=discord.ButtonStyle.danger
    )
    async def close(self, interaction, button):
        await interaction.response.send_modal(CloseReasonModal())


# ==========================================
# CLOSE CONFIRMATION
# ==========================================

class ConfirmCloseView(discord.ui.View):

    def __init__(self, channel):
        super().__init__(timeout=300)
        self.channel = channel
        self.message = None
        self.used = False

    async def interaction_check(self, interaction):
        reason = deny_reason(interaction.user, interaction.channel_id)

        if not reason and self.used:
            reason = "الزر انضغط من قبل."

        if reason:
            await interaction.response.send_message(reason, ephemeral=True)
            return False

        return True

    @discord.ui.button(label="حذف", style=discord.ButtonStyle.danger)
    async def delete(self, interaction, button):
        # الإغلاق يتنفذ مرة وحدة بعد إرسال السبب
        await interaction.response.send_modal(CloseReasonModal(self))

    @discord.ui.button(label="الغاء", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if self.used:
            return await interaction.response.defer()

        self.used = True
        self.stop()

        await interaction.response.edit_message(
            content="تم إلغاء الإغلاق، ورجع التكت مفتوحًا.", view=None
        )
        await set_locked(interaction.channel, False)

    async def on_timeout(self):
        # ما أحد ضغط: نفك القفل
        if self.used or not get_ticket(self.channel.id):
            return

        if self.channel.id in closing:
            return

        try:
            await set_locked(self.channel, False)

            if self.message:
                await self.message.edit(
                    content="انتهت مهلة التأكيد، رجع التكت مفتوحًا.",
                    view=None
                )
        except discord.HTTPException:
            logging.exception("تعذر فك قفل التكت %s", self.channel.id)


# ==========================================
# OWNER PANEL COMMAND
# ==========================================

@bot.command(name="تيكت")
async def ticket_panel(ctx):

    if ctx.channel.id != PANEL_CHANNEL_ID:
        return

    if not has_role(ctx.author, {ROLE_IDS["owner"]}):
        return

    embed = discord.Embed(
        title="🎫 قوانين التكت | Alora",
        description=(
            "افتح التكت لسبب واضح (شكوى، استفسار، تقديم، مشكلة).\n\n"
            "اكتب طلبك مباشرة أول ما تفتحه.\n\n"
            "تكت واحد لنفس الموضوع.\n\n"
            "احترم الإدارة والأطراف، والسب أو الاستهزاء ممنوع.\n\n"
            "لا تمنشن الإدارة بشكل متكرر، وانتظر ردهم.\n\n"
            "الشكوى لازم معها دليل (صورة أو فيديو) بدون تعديل.\n\n"
            "ممنوع البلاغات الكاذبة أو فتح تكت للمزح.\n\n"
            "محتوى التكت سري، لا تصوره ولا تنشره.\n\n"
            "لا ترسل كلمات مرور أو معلومات شخصية.\n\n"
            "التكت يتقفل بعد 12 ساعة بدون رد من العضو.\n\n"
            "⚠️ مخالفة القوانين تعرضك لقفل التكت أو العقوبة."
        ),
        color=discord.Color.from_rgb(115, 0, 35)
    )

    embed.set_footer(text="Alora • Ticket System")

    if not os.path.exists(IMAGE_FILE):
        return await ctx.send(
            "ملف الصورة ticket_banner.png غير موجود بجانب main.py."
        )

    file = discord.File(IMAGE_FILE, filename="ticket_banner.png")
    embed.set_image(url="attachment://ticket_banner.png")

    await ctx.send(embed=embed, file=file, view=PanelView())


# ==========================================
# TICKET COMMANDS
# ==========================================

def command_access(ctx):
    ticket = get_ticket(ctx.channel.id)

    return (
        ticket is not None
        and ctx.channel.id not in closing
        and is_staff(ctx.author)
        and can_manage(ctx.author, ticket)
    )


@bot.command(name="اوامر", aliases=["أوامر"])
async def ticket_commands(ctx):

    if not command_access(ctx):
        return

    embed = discord.Embed(
        title="أوامر إدارة التكت | Alora",
        description=(
            "`!اوامر` عرض الأوامر\n"
            "`!اضافة @العضو` إضافة عضو للتكت\n"
            "`!الغاء` إلغاء المطالبة\n"
            "`!سكر` قفل وحذف التكت"
        ),
        color=discord.Color.from_rgb(115, 0, 35)
    )

    await ctx.send(embed=embed)


@bot.command(name="اضافة", aliases=["إضافة", "اضافه", "إضافه"])
async def add_command(ctx, *, query: str = None):

    if not command_access(ctx):
        return

    if query is None:
        return await ctx.send("اختاري العضو:", view=AddMemberView())

    try:
        member = await commands.MemberConverter().convert(ctx, query)
    except commands.BadArgument:
        return await ctx.send("ما لقيت العضو، منشنه أو اكتب الآيدي.")

    await ctx.send(
        await add_to_ticket(ctx.channel, member),
        allowed_mentions=discord.AllowedMentions(
            everyone=False, roles=False, users=[member]
        )
    )


@bot.command(name="الغاء", aliases=["إلغاء"])
async def cancel_command(ctx):

    if not command_access(ctx):
        return

    success, message = await unclaim_ticket(ctx.channel, ctx.author)
    await ctx.send(message)


@bot.command(name="سكر")
async def close_command(ctx):

    if not command_access(ctx):
        return

    if get_ticket(ctx.channel.id)["locked"]:
        return await ctx.send("التكت ينتظر تأكيد الإغلاق.")

    await set_locked(ctx.channel, True)

    view = ConfirmCloseView(ctx.channel)
    view.message = await ctx.send(
        "هل انت متاكد تبي تسكر التيكت؟",
        view=view
    )


# ==========================================
# EVENTS
# ==========================================

@bot.event
async def on_message(message):

    if message.author.bot or message.guild is None:
        return

    ticket = get_ticket(message.channel.id)

    if ticket and not message.content.startswith(PREFIX):
        if message.author.id == ticket["opener_id"]:
            # العضو رد: نوقف العداد
            set_field(message.channel.id, "awaiting_member", 0)

        elif is_staff(message.author) and not ticket["awaiting_member"]:
            # الإدارة ردت: يبدأ عداد 12 ساعة
            set_field(message.channel.id, "last_user_message", time.time())
            set_field(message.channel.id, "awaiting_member", 1)

    await bot.process_commands(message)


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return

    logging.error("خطأ في أمر", exc_info=error)


@bot.event
async def on_guild_channel_delete(channel):
    # لو انحذف الروم يدوياً
    delete_ticket_data(channel.id)


# ==========================================
# AUTO CLOSE
# ==========================================

@tasks.loop(minutes=1)
async def auto_close():

    now = time.time()

    rows = db.execute("""
    SELECT channel_id, last_user_message
    FROM tickets
    WHERE awaiting_member = 1 AND locked = 0
    """).fetchall()

    for channel_id, waiting_since in rows:

        if now - waiting_since < TIMEOUT or channel_id in closing:
            continue

        try:
            channel = (
                bot.get_channel(channel_id)
                or await bot.fetch_channel(channel_id)
            )

            # تأكد إن العضو ما رد أثناء الدورة
            ticket = get_ticket(channel_id)

            if ticket and ticket["awaiting_member"]:
                await close_ticket(channel, automatic=True)

        except discord.NotFound:
            # الروم انحذف فعلاً
            delete_ticket_data(channel_id)

        except Exception:
            # خطأ مؤقت: ما نحذف شي ونحاول بعدين
            logging.exception("خطأ في الإغلاق التلقائي %s", channel_id)


@auto_close.before_loop
async def before_auto_close():
    await bot.wait_until_ready()


# ==========================================
# BOT READY
# ==========================================

async def unlock_stuck_tickets():
    """تكتات علقت مقفلة بسبب إعادة تشغيل البوت"""
    rows = db.execute(
        "SELECT channel_id FROM tickets WHERE locked = 1"
    ).fetchall()

    for (channel_id,) in rows:
        channel = bot.get_channel(channel_id)

        if channel:
            try:
                await set_locked(channel, False)
            except discord.HTTPException:
                logging.exception("تعذر فك قفل التكت %s", channel_id)


@bot.event
async def on_ready():

    print(f"Alora Ticket Bot Online: {bot.user}")
    logging.info("قاعدة البيانات: %s", DB_PATH)

    if not getattr(bot, "views_registered", False):
        bot.add_view(PanelView())
        bot.add_view(TicketControlView())
        bot.views_registered = True
        await unlock_stuck_tickets()

    if not auto_close.is_running():
        auto_close.start()


# ==========================================
# RUN
# ==========================================

if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN غير موجود في Railway Variables")

    bot.run(TOKEN)
