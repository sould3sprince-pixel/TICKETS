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

TOKEN = os.getenv("DISCORD_TOKEN_2")

PREFIX = "!"

PANEL_CHANNEL_ID = 1581183584402808992
LOG_CHANNEL_ID = 1581192050429141034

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

# ==========================================
# DATABASE
# ==========================================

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
    db.execute("""
    UPDATE settings
    SET value = value + 1
    WHERE name = 'counter'
    """)

    number = db.execute("""
    SELECT value FROM settings
    WHERE name = 'counter'
    """).fetchone()[0]

    db.commit()
    return number


def get_ticket(channel_id):
    row = db.execute("""
    SELECT channel_id, guild_id, opener_id,
           category, claimed_by, last_user_message
    FROM tickets
    WHERE channel_id = ?
    """, (channel_id,)).fetchone()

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
    db.execute("""
    INSERT INTO tickets
    VALUES (?, ?, ?, ?, NULL, ?)
    """, (
        channel.id,
        channel.guild.id,
        opener.id,
        category,
        time.time()
    ))

    db.commit()


def update_activity(channel_id):
    db.execute("""
    UPDATE tickets
    SET last_user_message = ?
    WHERE channel_id = ?
    """, (time.time(), channel_id))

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
    db.execute("""
    INSERT OR IGNORE INTO ticket_members
    VALUES (?, ?)
    """, (channel_id, member_id))

    db.commit()


def get_ticket_members(channel_id):
    rows = db.execute("""
    SELECT member_id
    FROM ticket_members
    WHERE channel_id = ?
    """, (channel_id,)).fetchall()

    return [row[0] for row in rows]


# ==========================================
# PERMISSIONS
# ==========================================

def has_role(member, roles):
    return any(role.id in roles for role in member.roles)


def is_staff(member):
    return has_role(member, STAFF_ROLES)


def is_privileged(member):
    return has_role(member, PRIVILEGED_ROLES)


def is_ticket(channel):
    return (
        isinstance(channel, discord.TextChannel)
        and get_ticket(channel.id) is not None
    )


def can_manage(member, ticket):
    if not ticket or not is_staff(member):
        return False

    if ticket["claimed_by"] is None:
        return True

    return (
        is_privileged(member)
        or member.id == ticket["claimed_by"]
    )


# ==========================================
# RESTORE PERMISSIONS
# ==========================================

async def restore_ticket_permissions(channel):
    ticket = get_ticket(channel.id)

    if not ticket:
        return

    claimed_by = ticket["claimed_by"]

    for role_id in STAFF_ROLES:
        role = channel.guild.get_role(role_id)

        if not role:
            continue

        allowed = (
            claimed_by is None
            or role_id in PRIVILEGED_ROLES
        )

        await channel.set_permissions(
            role,
            view_channel=allowed,
            send_messages=allowed,
            read_message_history=allowed
        )

    if claimed_by:
        claimant = channel.guild.get_member(claimed_by)

        if claimant:
            await channel.set_permissions(
                claimant,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True
            )

    member_ids = {
        ticket["opener_id"],
        *get_ticket_members(channel.id)
    }

    for member_id in member_ids:
        member = channel.guild.get_member(member_id)

        if member:
            await channel.set_permissions(
                member,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True
            )


async def lock_ticket(channel):
    ticket = get_ticket(channel.id)

    if not ticket:
        return

    for role_id in STAFF_ROLES:
        role = channel.guild.get_role(role_id)

        if role:
            await channel.set_permissions(
                role,
                send_messages=False
            )

    member_ids = {
        ticket["opener_id"],
        *get_ticket_members(channel.id)
    }

    for member_id in member_ids:
        member = channel.guild.get_member(member_id)

        if member:
            await channel.set_permissions(
                member,
                send_messages=False,
                attach_files=False,
                embed_links=False
            )


# ==========================================
# CLAIM TICKET
# ==========================================

async def claim_ticket(channel, member):
    ticket = get_ticket(channel.id)

    if not ticket:
        return False, "هذا الروم ليس تكت."

    if ticket["claimed_by"] is not None:
        return False, "التكت مستلم بالفعل."

    for role_id in STAFF_ROLES:
        role = channel.guild.get_role(role_id)

        if not role:
            continue

        allowed = role_id in PRIVILEGED_ROLES

        await channel.set_permissions(
            role,
            view_channel=allowed,
            send_messages=allowed,
            read_message_history=allowed
        )

    await channel.set_permissions(
        member,
        view_channel=True,
        send_messages=True,
        read_message_history=True,
        attach_files=True,
        embed_links=True
    )

    db.execute("""
    UPDATE tickets
    SET claimed_by = ?
    WHERE channel_id = ?
    """, (member.id, channel.id))

    db.commit()

    return True, f"تم استلام التكت بواسطة {member.mention}"


# ==========================================
# UNCLAIM TICKET
# ==========================================

async def unclaim_ticket(channel, member):
    ticket = get_ticket(channel.id)

    if not ticket:
        return False, "هذا الروم ليس تكت."

    if ticket["claimed_by"] is None:
        return False, "التكت غير مستلم."

    if not (
        is_privileged(member)
        or ticket["claimed_by"] == member.id
    ):
        return False, "ما تقدر تلغي مطالبة إداري آخر."

    db.execute("""
    UPDATE tickets
    SET claimed_by = NULL
    WHERE channel_id = ?
    """, (channel.id,))

    db.commit()

    await restore_ticket_permissions(channel)

    return True, "تم إلغاء المطالبة ورجع التكت لبقية الإدارة."


# ==========================================
# CLOSE TICKET
# ==========================================

async def close_ticket(channel, automatic=False):
    ticket = get_ticket(channel.id)

    if not ticket:
        return

    try:
        await lock_ticket(channel)

        if automatic:
            await channel.send(
                "انتهت مهلة عدم رد العضو لمدة 12 ساعة، "
                "سيتم إغلاق التكت."
            )

        await channel.send("سيتم حذف التيكت خلال")

        for number in ["3", "2", "1"]:
            await channel.send(number)
            await asyncio.sleep(1)

        log_channel = channel.guild.get_channel(
            LOG_CHANNEL_ID
        )

        if log_channel is None:
            try:
                log_channel = await bot.fetch_channel(
                    LOG_CHANNEL_ID
                )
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
        logging.error(
            "البوت لا يملك صلاحية حذف الروم."
        )

    except discord.HTTPException:
        logging.exception(
            "حدث خطأ أثناء إغلاق التكت."
        )


# ==========================================
# CREATE TICKET
# ==========================================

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

    mentions = []

    if admin_girls:
        mentions.append(admin_girls.mention)

    if admin_boys:
        mentions.append(admin_boys.mention)

    await channel.send(
        "ارحب/ي تفضل/ي تكلمي عن سبب التيكت "
        "و انتظري الادارة لين يجون\n"
        + " ".join(mentions),
        view=TicketControlView()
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
            discord.SelectOption(
                label=category,
                value=category
            )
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

        await interaction.response.defer(
            ephemeral=True
        )

        await create_ticket(
            interaction,
            category
        )


class PanelView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(PanelSelect())


# ==========================================
# CLAIM BUTTON
# ==========================================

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
                f"ما تقدر تستخدم الزر {interaction.user.mention}",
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


# ==========================================
# OPTIONS BUTTON
# ==========================================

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
                f"ما تقدر تستخدم الزر {interaction.user.mention}",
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


# ==========================================
# ADD MEMBER
# ==========================================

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

        if not isinstance(member, discord.Member):
            member = await interaction.guild.fetch_member(
                member.id
            )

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


# ==========================================
# TICKET OPTIONS
# ==========================================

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


# ==========================================
# CLOSE CONFIRMATION
# ==========================================

class ConfirmCloseView(discord.ui.View):

    def __init__(self):
        super().__init__(timeout=120)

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

        ticket = get_ticket(interaction.channel_id)

        if not can_manage(interaction.user, ticket):
            return await interaction.response.send_message(
                "هذا التكت مستلم من إداري آخر.",
                ephemeral=True
            )

        await restore_ticket_permissions(
            interaction.channel
        )

        await interaction.response.send_message(
            "تم إلغاء الإغلاق، ورجع التكت مفتوحًا."
        )


# ==========================================
# OWNER PANEL COMMAND
# ==========================================

@bot.command(name="تيكت")
async def ticket_panel(ctx):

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
            "التكت يتقفل بعد 12 ساعة بدون رد من العضو.\n\n"
            "⚠️ مخالفة القوانين تعرضك لقفل التكت أو العقوبة."
        ),
        color=discord.Color.from_rgb(115, 0, 35)
    )

    embed.set_footer(
        text="Alora • Ticket System"
    )

    if not os.path.exists(IMAGE_FILE):
        return await ctx.send(
            "ملف الصورة ticket_banner.png غير موجود بجانب main.py."
        )

    file = discord.File(
        IMAGE_FILE,
        filename="ticket_banner.png"
    )

    embed.set_image(
        url="attachment://ticket_banner.png"
    )

    await ctx.send(
        embed=embed,
        file=file,
        view=PanelView()
    )


# ==========================================
# TICKET COMMAND ACCESS
# ==========================================

def command_access(ctx):

    if not is_ticket(ctx.channel):
        return False

    ticket = get_ticket(ctx.channel.id)

    return can_manage(ctx.author, ticket)


# ==========================================
# !اوامر
# ==========================================

@bot.command(name="اوامر")
async def ticket_commands(ctx):

    if not command_access(ctx):
        return

    embed = discord.Embed(
        title="أوامر إدارة التكت | Alora",
        description=(
            "`!اوامر` عرض الأوامر\n"
            "`!الغاء` إلغاء المطالبة\n"
            "`!سكر` قفل التكت"
        ),
        color=discord.Color.from_rgb(115, 0, 35)
    )

    await ctx.send(embed=embed)


# ==========================================
# !الغاء
# ==========================================

@bot.command(name="الغاء")
async def cancel_command(ctx):

    if not command_access(ctx):
        return

    success, message = await unclaim_ticket(
        ctx.channel,
        ctx.author
    )

    await ctx.send(message)


# ==========================================
# !سكر
# ==========================================

@bot.command(name="سكر")
async def close_command(ctx):

    if not command_access(ctx):
        return

    await lock_ticket(ctx.channel)

    await ctx.send(
        "هل انت متاكد تبي تسكر التيكت؟",
        view=ConfirmCloseView()
    )


# ==========================================
# MESSAGE ACTIVITY
# ==========================================

@bot.event
async def on_message(message):

    if message.author.bot:
        return

    if is_ticket(message.channel):
        if not is_staff(message.author):
            update_activity(message.channel.id)

    await bot.process_commands(message)


# ==========================================
# AUTO CLOSE AFTER 12 HOURS
# ==========================================

@tasks.loop(minutes=1)
async def auto_close():

    now = time.time()

    rows = db.execute("""
    SELECT channel_id, last_user_message
    FROM tickets
    """).fetchall()

    for channel_id, last_message in rows:

        if now - last_message < TIMEOUT:
            continue

        channel = bot.get_channel(channel_id)

        if channel is None:
            try:
                channel = await bot.fetch_channel(
                    channel_id
                )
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


# ==========================================
# BOT READY
# ==========================================

@bot.event
async def on_ready():

    print(f"Alora Ticket Bot Online: {bot.user}")

    if not getattr(bot, "views_registered", False):
        bot.add_view(PanelView())
        bot.add_view(TicketControlView())

        bot.views_registered = True

    if not auto_close.is_running():
        auto_close.start()


# ==========================================
# RUN
# ==========================================

if not TOKEN:
    raise RuntimeError(
        "DISCORD_TOKEN_2 غير موجود في Railway Variables"
    )

bot.run(TOKEN)