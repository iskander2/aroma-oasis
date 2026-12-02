

from django.shortcuts import render, redirect, get_object_or_404
from .models import Product,Order, OrderItem
from django.contrib import messages
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth import login
from django.contrib.auth import logout
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserChangeForm
from .forms import ProfileForm
from django.db import transaction
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from .serializers import ProductSerializer,OrderSerializer, OrderCreateSerializer
from .permissions import IsAdminOrReadOnly
from rest_framework.permissions import IsAuthenticated,IsAdminUser
from .tasks import send_order_notification, send_customer_confirmation


def home(request):
    search_query = request.GET.get("search", "").strip()

    products = Product.objects.all().order_by("name", "volume_ml")

    if search_query:
        products = products.filter(name__icontains=search_query)

    cart = request.session.get("cart", {})

    for product in products:
        in_cart = cart.get(str(product.id), 0)
        product.available_quantity = product.quantity - in_cart

    return render(request, "shop/home.html", {
        "products": products,
        "search_query": search_query
    })

def product_detail(request, product_id):
    product = get_object_or_404(Product, id=product_id)

    variants = list(
        Product.objects.filter(
            name=product.name
        ).order_by("volume_ml")
    )

    # Ищем описание и характеристики среди всех объёмов
    fields = [
        "description",
        "top_notes",
        "heart_notes",
        "base_notes",
        "longevity",
        "sillage",
    ]

    for field in fields:
        if not getattr(product, field):
            for variant in variants:
                value = getattr(variant, field)
                if value:
                    setattr(product, field, value)
                    break

    cart = request.session.get("cart", {})

    for variant in variants:
        in_cart = cart.get(str(variant.id), 0)
        variant.available_quantity = variant.quantity - in_cart

    product.available_quantity = (
        product.quantity - cart.get(str(product.id), 0)
    )

    return render(request, "shop/product_detail.html", {
        "product": product,
        "variants": variants,
    })

def buy_product(request, product_id):
    product = get_object_or_404(Product, id=product_id)

    if request.method == "POST":
        if product.quantity > 0:
            product.quantity -= 1
            product.save()

    return redirect("home")

@require_POST
def add_to_cart(request, product_id):
    product = get_object_or_404(Product, id=product_id)

    cart = request.session.get("cart", {})
    product_id = str(product_id)

    if product_id in cart:
        if cart[product_id] < product.quantity:
            cart[product_id] += 1
        else:
            message = "Больше товара нет на складе!"
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({"success": False, "message": message})
            messages.error(request, message)
    else:
        if product.quantity > 0:
            cart[product_id] = 1
        else:
            message = "Товара нет на складе!"
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return JsonResponse({"success": False, "message": message})
            messages.error(request, message)

    request.session["cart"] = cart

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"success": True})

    return redirect(request.META.get("HTTP_REFERER", "/"))


@require_POST
def remove_from_cart(request, product_id):
    cart = request.session.get("cart", {})

    cart.pop(str(product_id), None)

    request.session["cart"] = cart

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"success": True})

    return redirect("cart_detail")

def cart_detail(request):
    cart = request.session.get("cart", {})
    cart_products = []
    total = 0

    for product_id, quantity in list(cart.items()):
        product = Product.objects.filter(id=product_id).first()

        # Если товара больше нет в базе — убираем его из корзины
        if product is None:
            cart.pop(product_id, None)
            continue

        cart_products.append({
            "product": product,
            "quantity": quantity
        })

        total += product.price * quantity

    request.session["cart"] = cart

    return render(request, "shop/cart.html", {
        "cart_products": cart_products,
        "total": total
    })

@require_POST
def checkout(request):
    if not request.user.is_authenticated:
        return redirect("login")

    cart = request.session.get("cart", {})

    if not cart:
        messages.error(request, "Корзина пуста!")
        return redirect("cart_detail")

    customer_name = request.POST.get("customer_name", "").strip()
    phone = request.POST.get("phone", "").strip()
    address = request.POST.get("address", "").strip()
    email = request.POST.get("email", "").strip()

    if not customer_name or not phone or not address:
        messages.error(request, "Заполните все поля!")
        return redirect("cart_detail")

    cart_items = {
        int(product_id): int(quantity)
        for product_id, quantity in cart.items()
    }

    if any(quantity <= 0 for quantity in cart_items.values()):
        messages.error(request, "Некорректное количество товара!")
        return redirect("cart_detail")

    with transaction.atomic():

        products = Product.objects.select_for_update().filter(
            id__in=cart_items.keys()
        ).order_by("id")

        products = list(products)

        if len(products) != len(cart_items):
            messages.error(request, "Некоторые товары больше не существуют!")
            return redirect("cart_detail")

        total = 0

        for product in products:
            quantity = cart_items[product.id]

            if product.quantity < quantity:
                messages.error(
                    request,
                    f"Недостаточно товара «{product.name}» на складе!"
                )
                return redirect("cart_detail")

            total += product.price * quantity

        order = Order.objects.create(
            user=request.user,
            total_price=total,
            customer_name=customer_name,
            phone=phone,
            email=email,
            address=address
        )

        for product in products:
            quantity = cart_items[product.id]

            OrderItem.objects.create(
                order=order,
                product=product,
                product_name=product.name,
                price=product.price,
                volume_ml=product.volume_ml,
                quantity=quantity
            )

            product.quantity -= quantity
            product.save(update_fields=["quantity"])
        transaction.on_commit(
            lambda: send_order_notification.delay(order.id),
            robust=True
            )
        if email:
            transaction.on_commit(
                lambda: send_customer_confirmation.delay(order.id),
                robust=True
            )


    request.session["cart"] = {}

    return redirect("order_detail", order_id=order.id)


@require_POST
def increase_quantity(request, product_id):
    cart = request.session.get("cart", {})
    product_id = str(product_id)

    if product_id in cart:
        product = get_object_or_404(Product, id=product_id)

        if cart[product_id] < product.quantity:
            cart[product_id] += 1
        else:
            messages.error(request, "Больше товара нет на складе!")

    request.session["cart"] = cart

    return redirect("cart_detail")

@require_POST
def decrease_quantity(request, product_id):
    cart = request.session.get("cart", {})

    product_id = str(product_id)

    if product_id in cart:
        cart[product_id] -= 1

        if cart[product_id] <= 0:
            del cart[product_id]

    request.session["cart"] = cart

    return redirect("cart_detail")

@login_required
def order_detail(request, order_id):
    order = get_object_or_404(
        Order,
        id=order_id,
        user=request.user
    )

    return render(request, "shop/order_detail.html", {
        "order": order
    })

def register(request):
    if request.method == "POST":
        form = UserCreationForm(request.POST)

        if form.is_valid():
            user = form.save()
            login(request, user)
            return redirect("home")
    else:
        form = UserCreationForm()

    return render(request, "shop/register.html", {
        "form": form
    })

@require_POST
def logout_view(request):
    logout(request)
    return redirect('home')

@login_required
def my_orders(request):
    orders = Order.objects.filter(user=request.user).order_by('-created_at')

    return render(request, 'shop/my_orders.html', {
        'orders': orders
    })


@login_required
def profile(request):
    if request.method == 'POST':
        form = ProfileForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, 'Профиль успешно обновлён!')
            return redirect('profile')
    else:
        form = ProfileForm(instance=request.user)

    orders_count = Order.objects.filter(user=request.user).count()

    total_spent = sum(
        order.total_price
        for order in Order.objects.filter(user=request.user)
    )

    return render(request, 'shop/profile.html', {
        'orders_count': orders_count,
        'total_spent': total_spent,
        'form': form
    })

@api_view(['GET','POST'])
@permission_classes([IsAdminOrReadOnly])
def product_list(request):
    if request.method == 'GET':
        products = Product.objects.all()
        serializer = ProductSerializer(products, many=True)
        return Response(serializer.data)
    elif request.method == 'POST':
        serializer = ProductSerializer(data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=201)
        return Response(serializer.errors, status=400)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def my_orders_api(request):
    orders = Order.objects.filter(user=request.user).order_by('-created_at')

    serializer = OrderSerializer(orders, many=True)

    return Response(serializer.data)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def my_order_detail_api(request, order_id):
    order = get_object_or_404(
        Order,
        id=order_id,
        user=request.user
    )

    serializer = OrderSerializer(order)

    return Response(serializer.data)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def create_order_api(request):
    serializer = OrderCreateSerializer(data=request.data)

    if not serializer.is_valid():
        return Response(serializer.errors, status=400)

    data = serializer.validated_data

    # Суммируем количество, если один товар указан несколько раз
    requested = {}

    for item in data['items']:
        product_id = item['product_id']
        quantity = item['quantity']

        requested[product_id] = requested.get(product_id, 0) + quantity

    with transaction.atomic():

        # Блокируем выбранные товары на время транзакции
        products = Product.objects.select_for_update().filter(
            id__in=requested.keys()
        ).order_by('id')

        products_by_id = {
            product.id: product for product in products
        }

        if len(products_by_id) != len(requested):
            return Response(
                {'error': 'Один из товаров больше не существует.'},
                status=400
            )

        # Повторно проверяем остатки после получения блокировки
        for product_id, quantity in requested.items():
            product = products_by_id[product_id]

            if product.quantity < quantity:
                return Response(
                    {'error': f'Недостаточно товара: {product.name}'},
                    status=400
                )

        total = sum(
            products_by_id[item['product_id']].price * item['quantity']
            for item in data['items']
        )

        order = Order.objects.create(
            user=request.user,
            customer_name=data['customer_name'],
            phone=data['phone'],
            address=data['address'],
            total_price=total
        )

        for item in data['items']:
            product = products_by_id[item['product_id']]

            OrderItem.objects.create(
                order=order,
                product=product,
                product_name=product.name,
                price=product.price,
                volume_ml=product.volume_ml,
                quantity=item['quantity']
            )

        # Списываем суммарное количество каждого товара
        for product_id, quantity in requested.items():
            product = products_by_id[product_id]
            product.quantity -= quantity
            product.save(update_fields=['quantity'])

    return Response(
        OrderSerializer(order).data,
        status=201
    )


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def cancel_order_api(request, order_id):
    order = get_object_or_404(
        Order,
        id=order_id,
        user=request.user
    )

    if order.status != 'new':
        return Response(
            {'error': 'Этот заказ нельзя отменить.'},
            status=400
        )

    with transaction.atomic():

        for item in order.items.all():

            if item.product:
                item.product.quantity += item.quantity
                item.product.save()

        order.status = 'cancelled'
        order.save()

    serializer = OrderSerializer(order)

    return Response(serializer.data)
@api_view(['PATCH'])
@permission_classes([IsAdminUser])
def update_order_status_api(request, order_id):
    order = get_object_or_404(Order, id=order_id)

    new_status = request.data.get('status')

    allowed_transitions = {
        'new': 'confirmed',
        'confirmed': 'paid',
        'paid': 'shipped',
        'shipped': 'completed',
    }

    expected_status = allowed_transitions.get(order.status)

    if new_status != expected_status:
        return Response(
            {'error': 'Недопустимый переход статуса заказа.'},
            status=400
        )

    order.status = new_status
    order.save()

    serializer = OrderSerializer(order)

    return Response(serializer.data)

@api_view(['GET','PATCH','DELETE'])
@permission_classes([IsAdminOrReadOnly])
def api_product_detail(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    if request.method == 'DELETE':
        product.delete()
        return Response(status=204)
    if request.method == 'PATCH':
        serializer = ProductSerializer(
            product,
            data=request.data,
            partial=True
        )
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)

        return Response(serializer.errors, status=400)
    serializer = ProductSerializer(product)
    return Response(serializer.data)

@api_view(['GET'])
@permission_classes([IsAdminUser])
def all_orders_api(request):
    orders = Order.objects.all().order_by('-created_at')

    serializer = OrderSerializer(orders, many=True)

    return Response(serializer.data)