import os
import time
import asyncio
import sqlite3
import logging
import discord

from discord.ext import commands, tasks

# =====================================
# ALORA TICKET BOT
# =====================================

TOKEN = os.getenv("DISCORD_TOKEN")

PREFIX = "!"

PANEL_CHANNEL_ID = 1581183584402808992
LOG_CHANNEL_ID = 1581192050429141034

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

PRIVILEGED_ROLES = {
    ROLE_IDS["owner"],
    ROLE_IDS["co_owner"],
    ROLE_IDS["developer"],
}

TICKET_TYPES = [
    "شكوى عن عضو",
    "شكوى عن اداري",
    "استلام رتبة مستحقة",
    "طلب شراكة مع سيرفر آخر",
    "طلب استفسار",
    "توثيق البنات",
]

TIMEOUT = 12 * 60 * 60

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

# =====================================
# DATABASE
# =====================================

db = sqlite3.connect("tickets.db")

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
INSERT OR IGNORE INTO settings(name, value)
VALUES('counter', 0)
""")

db.commit()


def next_number():
    db.execute(
        "UPDATE settings SET value = value + 1 WHERE name = 'counter'"
    )
    number = db.execute(
        "SELECT value FROM settings WHERE name = 'counter'"
    ).fetchone()[0]
    db.commit()
    return number


def get_ticket(channel_id):
    row = db.execute(
        "SELECT * FROM tickets WHERE channel_id = ?",
        (channel_id,)
    ).fetchone()

    if not row:
        return None

    return {
        "channel_id": row[0],
        "guild_id": row[1],
        "opener_id": row[2],
        "category": row[3],
        "claimed_by": row[4],
        "last_user_message": row[5],
    }


def save_ticket(channel, opener, category):
    now = time.time()

    db.execute("""
        INSERT INTO tickets
        (channel_id, guild_id, opener_id, category,
         claimed_by, last_user_message)
        VALUES (?, ?, ?, ?, NULL, ?)
    """, (
        channel.id,
        channel.guild.id,
        opener.id,
        category,
        now
    ))

    db.commit()


def update_activity(channel_id):
    db.execute(
        "UPDATE tickets SET last_user_message = ? WHERE channel_id = ?",
        (time.time(), channel_id)
    )
    db.commit()


def delete_ticket_data(channel_id):
    db.execute(
        "DELETE FROM tickets WHERE channel_id = ?",
        (channel_id,)
    )

    db.execute(
        "DELETE FROM ticket_members WHERE channel_id = ?",
        (channel_id,)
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


# =====================================
# PERMISSIONS
# =====================================

def has_role(member, roles):
    return any(role.id in roles for role in member.roles)


def is_staff(member):
    return has_role(member, STAFF_ROLES)


def is_privileged(member):
    return has_role(member, PRIVILEGED_ROLES)


def can_manage(member, ticket):
    if not is_staff(member):
        return False

    if ticket and ticket["claimed_by"]:
        return (
            is_privileged(member)
            or member.id == ticket["claimed_by"]
        )

    return True


def is_ticket(channel):
    return (
        isinstance(channel, discord.TextChannel)
        and get_ticket(channel.id) is not None
    )


# =====================================
# LOCK / UNLOCK
# =====================================

async def lock_ticket(channel, locked=True):
    ticket = get_ticket(channel.id)

    if not ticket:
        return

    member_ids = {
        ticket["opener_id"],
        *get_ticket_members(channel.id)
    }

    for member_id in member_ids:
        member = channel.guild.get_member(member_id)

        if member is None:
            try:
                member = await channel.guild.fetch_member(member_id)
            except discord.HTTPException:
                continue

        overwrite = channel.overwrites_for(member)

        overwrite.view_channel = True
        overwrite.send_messages = not locked
        overwrite.attach_files = not locked
        overwrite.embed_links = not locked

        await channel.set_permissions(
            member,
            overwrite=overwrite
        )


# =====================================
# CLAIM TICKET
# =====================================

async def claim_ticket(channel, member):
    ticket = get_ticket(channel.id)

    if not ticket:
        return False, "هذا الروم ليس تكت."

    if ticket["claimed_by"]:
        return False, "التكت مستلم بالفعل."

    # إخفاء التكت عن جميع رتب الإدارة
    for role_id in STAFF_ROLES:
        role = channel.guild.get_role(role_id)

        if role:
            privileged = role_id in PRIVILEGED_ROLES

            await channel.set_permissions(
                role,
                view_channel=privileged,
                send_messages=privileged,
                read_message_history=privileged
            )

    # السماح للإداري المستلم بالدخول
    await channel.set_permissions(
        member,
        view_channel=True,
        send_messages=True,
        read_message_history=True,
        attach_files=True,
        embed_links=True
    )

    db.execute(
        "UPDATE tickets SET claimed_by = ? WHERE channel_id = ?",
        (member.id, channel.id)
    )

    db.commit()

    return True, f"تم استلام التكت بواسطة {member.mention}"


# =====================================
# UNCLAIM TICKET
# =====================================

async def unclaim_ticket(channel, member):
    ticket = get_ticket(channel.id)

    if not ticket or not ticket["claimed_by"]:
        return False, "التكت غير مستلم."

    if not (
        is_privileged(member)
        or ticket["claimed_by"] == member.id
    ):
        return False, "ما تقدر تلغي مطالبة إداري آخر."

    claimer = channel.guild.get_member(ticket["claimed_by"])

    if claimer:
        await channel.set_permissions(
            claimer,
            overwrite=None
        )

    # إعادة ظهور التكت لبقية الإدارة
    for role_id in STAFF_ROLES:
        role = channel.guild.get_role(role_id)

        if role:
            await channel.set_permissions(
                role,
                view_channel=True,
                send_messages=True,
                read_message_history=True
            )

    db.execute(
        "UPDATE tickets SET claimed_by = NULL WHERE channel_id = ?",
        (channel.id,)
    )

    db.commit()

    return True, "تم إلغاء المطالبة."


# =====================================
# CLOSE TICKET
# =====================================

async def close_ticket(channel, automatic=False):
    ticket = get_ticket(channel.id)

    if not ticket:
        return

    try:
        await lock_ticket(channel, True)

        if automatic:
            await channel.send(
                "انتهت مهلة عدم رد العضو لمدة 12 ساعة، سيتم إغلاق التكت."
            )

        await channel.send("سيتم حذف التيكت خلال")

        for number in ["3", "2", "1"]:
            await channel.send(number)
            await asyncio.sleep(1)

        log_channel = channel.guild.get_channel(LOG_CHANNEL_ID)

        if log_channel is None:
            try:
                log_channel = await bot.fetch_channel(LOG_CHANNEL_ID)
            except discord.HTTPException:
                log_channel = None

        if log_channel:
            opener = channel.guild.get_member(
                ticket["opener_id"]
            )

            claimed = None

            if ticket["claimed_by"]:
                claimed = channel.guild.get_member(
                    ticket["claimed_by"]
                )

            embed = discord.Embed(
                title="سجل التكت | Alora",
                color=discord.Color.from_rgb(115, 0, 35)
            )

            embed.add_field(
                name="تم فتح التيكت بواسطة",
                value=(
                    opener.mention
                    if opener
                    else f"<@{ticket['opener_id']}>"
                ),
                inline=False
            )

            embed.add_field(
                name="السبب",
                value=ticket["category"],
                inline=False
            )

            embed.add_field(
                name="تم استلام التيكت",
                value=(
                    claimed.mention
                    if claimed
                    else "لم يتم استلام التيكت"
                ),
                inline=False
            )

            await log_channel.send(embed=embed)

        delete_ticket_data(channel.id)

        await channel.delete(
            reason="Alora ticket closed"
        )

    except discord.NotFound:
        delete_ticket_data(channel.id)

    except discord.Forbidden:
        logging.error("البوت لا يملك صلاحية حذف الروم.")

    except discord.HTTPException:
        logging.exception("حدث خطأ أثناء إغلاق التكت.")


# =====================================
# CREATE TICKET
# =====================================

async def create_ticket(interaction, category):
    guild = interaction.guild
    opener = interaction.user

    number = next_number()

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=False
        ),

        opener: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True
        ),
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

    for role_id in STAFF_ROLES:
        role = guild.get_role(role_id)

        if role:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True
            )

    channel = await guild.create_text_channel(
        name=f"ticket-{number}",
        overwrites=overwrites,
        reason=f"Ticket opened by {opener}"
    )

    save_ticket(channel, opener, category)

    admin_girls = guild.get_role(
        ROLE_IDS["admin_girls"]
    )

    admin_boys = guild.get_role(
        ROLE_IDS["admin_boys"]
    )

    mentions = ""

    if admin_girls:
        mentions += admin_girls.mention + " "

    if admin_boys:
        mentions += admin_boys.mention

    await channel.send(
        "ارحب/ي تفضل/ي تكلمي عن سبب التيكت و انتظري الادارة لين يجون\n"
        + mentions,
        view=TicketControlView()
    )

    await interaction.response.send_message(
        f"تم فتح تكتك: {channel.mention}",
        ephemeral=True
    )


# =====================================
# PANEL BUTTON
# =====================================

class PanelButton(discord.ui.Button):

    def __init__(self):
        super().__init__(
            label="خيارات التيكت من هنا 📩",
            style=discord.ButtonStyle.secondary,
            custom_id="alora_panel_button"
        )

    async def callback(self, interaction):
        await interaction.response.send_message(
            "اختاري نوع التيكت:",
            view=TicketTypeView(),
            ephemeral=True
        )


class PanelView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(PanelButton())


# =====================================
# TICKET TYPE BUTTONS
# =====================================

class TypeButton(discord.ui.Button):

    def __init__(self, category, row):
        super().__init__(
            label=category,
            style=discord.ButtonStyle.primary,
            row=row
        )

        self.category = category

    async def callback(self, interaction):
        await create_ticket(
            interaction,
            self.category
        )


class TicketTypeView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=180)

        for index, category in enumerate(TICKET_TYPES):
            self.add_item(
                TypeButton(category, index // 3)
            )


# =====================================
# TICKET CLAIM BUTTON
# =====================================

class ClaimButton(discord.ui.Button):

    def __init__(self):
        super().__init__(
            label="استلام",
            style=discord.ButtonStyle.success,
            custom_id="alora_claim"
        )

    async def callback(self, interaction):
        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "ما تقدر تستخدم الزر",
                ephemeral=True
            )

        ticket = get_ticket(interaction.channel_id)

        if not can_manage(interaction.user, ticket):
            return await interaction.response.send_message(
                "هذا التكت مستلم من إداري آخر.",
                ephemeral=True
            )

        success, message = await claim_ticket(
            interaction.channel,
            interaction.user
        )

        await interaction.response.send_message(
            message,
            ephemeral=True
        )


# =====================================
# TICKET OPTIONS BUTTON
# =====================================

class OptionsButton(discord.ui.Button):

    def __init__(self):
        super().__init__(
            label="خيارات التيكت",
            style=discord.ButtonStyle.secondary,
            custom_id="alora_options"
        )

    async def callback(self, interaction):
        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "ما تقدر تستخدم الزر",
                ephemeral=True
            )

        ticket = get_ticket(interaction.channel_id)

        if not can_manage(interaction.user, ticket):
            return await interaction.response.send_message(
                "هذا التكت مستلم من إداري آخر.",
                ephemeral=True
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


# =====================================
# ADD MEMBER SELECT
# =====================================

class AddMemberSelect(discord.ui.UserSelect):

    def __init__(self):
        super().__init__(
            placeholder="اختاري العضو",
            min_values=1,
            max_values=1
        )

    async def callback(self, interaction):
        ticket = get_ticket(interaction.channel_id)

        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "ما تقدر تستخدم الزر",
                ephemeral=True
            )

        if not can_manage(interaction.user, ticket):
            return await interaction.response.send_message(
                "هذا التكت مستلم من إداري آخر.",
                ephemeral=True
            )

        member = self.values[0]

        await interaction.channel.set_permissions(
            member,
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True
        )

        add_ticket_member(
            interaction.channel_id,
            member.id
        )

        await interaction.response.send_message(
            f"تمت إضافة {member.mention} إلى التكت.",
            ephemeral=True
        )


class AddMemberView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=120)
        self.add_item(AddMemberSelect())


# =====================================
# OPTIONS MENU
# =====================================

class TicketOptionsView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=180)

    @discord.ui.button(
        label="إلغاء المطالبة",
        style=discord.ButtonStyle.secondary
    )
    async def unclaim(self, interaction, button):

        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "ما تقدر تستخدم الزر",
                ephemeral=True
            )

        ticket = get_ticket(interaction.channel_id)

        if not can_manage(interaction.user, ticket):
            return await interaction.response.send_message(
                "هذا التكت مستلم من إداري آخر.",
                ephemeral=True
            )

        success, message = await unclaim_ticket(
            interaction.channel,
            interaction.user
        )

        await interaction.response.send_message(
            message,
            ephemeral=True
        )

    @discord.ui.button(
        label="إضافة عضو إلى التيكت",
        style=discord.ButtonStyle.primary
    )
    async def add_member(self, interaction, button):

        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "ما تقدر تستخدم الزر",
                ephemeral=True
            )

        ticket = get_ticket(interaction.channel_id)

        if not can_manage(interaction.user, ticket):
            return await interaction.response.send_message(
                "هذا التكت مستلم من إداري آخر.",
                ephemeral=True
            )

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

        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "ما تقدر تستخدم الزر",
                ephemeral=True
            )

        ticket = get_ticket(interaction.channel_id)

        if not can_manage(interaction.user, ticket):
            return await interaction.response.send_message(
                "هذا التكت مستلم من إداري آخر.",
                ephemeral=True
            )

        await interaction.response.send_message(
            "سيتم إغلاق التكت."
        )

        await close_ticket(interaction.channel)


# =====================================
# CLOSE CONFIRMATION
# =====================================

class ConfirmCloseView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=60)

    @discord.ui.button(
        label="حذف",
        style=discord.ButtonStyle.danger
    )
    async def delete(self, interaction, button):

        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "ما تقدر تستخدم الزر",
                ephemeral=True
            )

        ticket = get_ticket(interaction.channel_id)

        if not can_manage(interaction.user, ticket):
            return await interaction.response.send_message(
                "هذا التكت مستلم من إداري آخر.",
                ephemeral=True
            )

        await interaction.response.send_message(
            "تم تأكيد حذف التكت."
        )

        await close_ticket(interaction.channel)

    @discord.ui.button(
        label="الغاء",
        style=discord.ButtonStyle.secondary
    )
    async def cancel(self, interaction, button):

        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "ما تقدر تستخدم الزر",
                ephemeral=True
            )

        await lock_ticket(
            interaction.channel,
            False
        )

        await interaction.response.send_message(
            "تم إلغاء الإغلاق، ورجع التكت مفتوحًا."
        )


# =====================================
# !تيكت COMMAND
# =====================================

@bot.command(name="تيكت")
async def ticket_panel(ctx):

    # الأمر لا يستجيب إلا للأونر وفي روم اللوحة
    if ctx.channel.id != PANEL_CHANNEL_ID:
        return

    if not has_role(
        ctx.author,
        {ROLE_IDS["owner"]}
    ):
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
            "التكت يتقفل بعد 12 ساعة من آخر رسالة للعضو.\n\n"
            "⚠️ مخالفة القوانين تعرضك لقفل التكت أو العقوبة."
        ),
        color=discord.Color.from_rgb(115, 0, 35)
    )

    embed.set_footer(
        text="Alora • Ticket System"
    )

    await ctx.send(
        embed=embed,
        view=PanelView()
    )


# =====================================
# !اوامر
# =====================================

def command_access(ctx):

    if not is_ticket(ctx.channel):
        return False

    ticket = get_ticket(ctx.channel.id)

    return can_manage(ctx.author, ticket)


@bot.command(name="اوامر")
async def ticket_commands(ctx):

    if not command_access(ctx):
        return

    embed = discord.Embed(
        title="أوامر إدارة التكت | Alora",
        color=discord.Color.from_rgb(115, 0, 35),
        description=(
            "`!اوامر` عرض الأوامر\n"
            "`!الغاء` إلغاء المطالبة\n"
            "`!سكر` قفل التكت"
        )
    )

    await ctx.send(embed=embed)


# =====================================
# !الغاء
# =====================================

@bot.command(name="الغاء")
async def cancel_command(ctx):

    if not command_access(ctx):
        return

    success, message = await unclaim_ticket(
        ctx.channel,
        ctx.author
    )

    await ctx.send(message)


# =====================================
# !سكر
# =====================================

@bot.command(name="سكر")
async def close_command(ctx):

    if not command_access(ctx):
        return

    await lock_ticket(ctx.channel, True)

    await ctx.send(
        "هل انت متاكد تبي تسكر التيكت؟",
        view=ConfirmCloseView()
    )


# =====================================
# MESSAGE ACTIVITY
# =====================================

@bot.event
async def on_message(message):

    if message.author.bot:
        return

    if is_ticket(message.channel):

        if not is_staff(message.author):
            update_activity(message.channel.id)

    await bot.process_commands(message)


# =====================================
# AUTO CLOSE AFTER 12 HOURS
# =====================================

@tasks.loop(minutes=1)
async def auto_close():

    now = time.time()

    rows = db.execute(
        "SELECT channel_id, last_user_message FROM tickets"
    ).fetchall()

    for channel_id, last_message in rows:

        if now - last_message < TIMEOUT:
            continue

        channel = bot.get_channel(channel_id)

        if channel is None:
            try:
                channel = await bot.fetch_channel(channel_id)
            except discord.HTTPException:
                delete_ticket_data(channel_id)
                continue

        if isinstance(channel, discord.TextChannel):
            await close_ticket(
                channel,
                automatic=True
            )


@auto_close.before_loop
async def before_auto_close():
    await bot.wait_until_ready()


# =====================================
# BOT READY
# =====================================

@bot.event
async def on_ready():

    print(f"Alora Ticket Bot Online: {bot.user}")

    if not auto_close.is_running():
        auto_close.start()


# =====================================
# RUN
# =====================================

if not TOKEN:
    raise RuntimeError(
        "DISCORD_TOKEN غير موجود في Environment Variables"
    )

bot.run(TOKEN)
